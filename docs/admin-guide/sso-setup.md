# SSO Setup (OIDC)

This guide explains how to enable Single Sign-On (SSO) for Speakr using any OpenID Connect (OIDC) identity provider such as Keycloak, Azure AD/Entra ID, Google, or Auth0.

An LDAP directory or Active Directory is connected either through an OIDC provider that reads the directory (Keycloak and Authentik can act as such a broker), which is described here, or directly with the login and password of the directory, which is described in [LDAP and Active Directory Setup](ldap-setup.md). The broker keeps multi-factor authentication; the direct sign-in has none.

## Prerequisites

- Speakr server reachable by the IdP at the redirect URL you configure.
- Client ID and Client Secret issued by your IdP.
- OIDC discovery (well-known) URL from your IdP.

## Required environment variables

Set these variables (see section 17 of the reference, `config/env.example`; `config/env.sso.example` is a merge-only supplement):

```
ENABLE_SSO=true
SSO_PROVIDER_NAME=Keycloak
SSO_CLIENT_ID=speakr
SSO_CLIENT_SECRET=change-me
SSO_DISCOVERY_URL=https://keycloak.example.com/realms/master/.well-known/openid-configuration
SSO_REDIRECT_URI=https://speakr.example.com/auth/sso/callback

# Auto-registration (email domain filter)
SSO_AUTO_REGISTER=true
SSO_ALLOWED_DOMAINS=example.com,company.org

# Disable password login for regular users (optional)
SSO_DISABLE_PASSWORD_LOGIN=false

# Claim mapping (optional)
SSO_DEFAULT_USERNAME_CLAIM=preferred_username
SSO_DEFAULT_NAME_CLAIM=name
```

Restart Speakr after updating environment variables.

## Claim expectations

- `sub` (required): stable subject identifier.
- `email` (recommended): used for matching and domain allowlist.
- `preferred_username` or `name`: used for username/full name if provided.

The claims may live in the ID token or at the UserInfo endpoint; both work. When the ID token carries only the bare claims (`sub`, `iss`, `aud`), as Keycloak, Azure AD, and LemonLDAP::NG do by default, Speakr fetches the UserInfo endpoint automatically and merges its claims, verifying the endpoint's `sub` matches the ID token's. No mapper configuration is needed on the IdP side to embed claims in the ID token.

## Keycloak quick start

1. In Keycloak, create a new client (e.g., `speakr`) with:
    - **Client Type**: OpenID Connect
    - **Access Type**: Confidential
    - **Valid Redirect URI**: `https://your-host/auth/sso/callback`
    - **Web Origins**: `+` (or your domain)
2. Copy the **Client ID** and **Client Secret**.
3. Note the **OpenID Endpoint Configuration** (discovery) URL, typically:
    `https://<host>/realms/<realm>/.well-known/openid-configuration`

4. Set the environment variables accordingly and restart Speakr.

## Azure AD / Entra ID quick start

1. Create an App Registration.
2. Add a **Web Redirect URI**: `https://your-host/auth/sso/callback`.
3. Grant API permissions: `openid`, `profile`, `email`.
4. Create a client secret.
5. Discovery URL format:
    `https://login.microsoftonline.com/<tenant-id>/v2.0/.well-known/openid-configuration`

6. Set variables and restart.

## Google quick start

1. Create OAuth credentials (Web application).
2. Add authorized redirect URI: `https://your-host/auth/sso/callback`.
3. Use discovery URL:
    `https://accounts.google.com/.well-known/openid-configuration`

4. Set variables and restart.

## Auth0 quick start

1. Create a Regular Web Application.
2. Allowed Callback URLs: `https://your-host/auth/sso/callback`.
3. Discovery URL:
    `https://<your-tenant>.auth0.com/.well-known/openid-configuration`

4. Set variables and restart.

## Auto-registration behavior

- If `SSO_AUTO_REGISTER=true`, new users are created on first sign-in when their email domain is allowed (or when allowlist is empty).
- If `SSO_AUTO_REGISTER=false`, only existing users with a linked SSO subject can sign in.
- Email domain allowlist is enforced only when an email is present.
- With `REGISTRATION_REQUIRES_APPROVAL=true`, a new account is created at the first SSO sign-in, but the sign-in is refused until an administrator approves the account in **Admin > Users**. An existing account that is pending is not linked or changed by a refused sign-in, and the admin right from `SSO_ADMIN_GROUPS` is updated at the first sign-in after the approval. See [Approving New Accounts](user-management.md#approving-new-accounts).

## Staying signed in

A **Remember me** option is shown below the SSO button on the sign-in page. When it is ticked, the sign-in lasts `REMEMBER_COOKIE_DAYS` days (default 30); otherwise it ends when the browser is closed. Before v0.10.15, every SSO sign-in was remembered for a year.

## Disabling password login

Set `SSO_DISABLE_PASSWORD_LOGIN=true` to enforce SSO-only authentication for regular users. When enabled:

- The sign-in page shows only the SSO sign-in button
- Regular users cannot sign in with email/password
- **Administrators can still use password sign-in** as a fallback (behind the "Administrator sign-in" link)
- [LDAP sign-in](ldap-setup.md), when it is configured, is off as well, since it is a password sign-in

This is useful for organizations that want to enforce SSO for all users while keeping emergency admin access available.

## Access and Administrators From Groups

Access to Speakr and the admin right can be taken from a claim of the provider that lists the groups or the roles of the user. Four variables in `.env` control this. All four are unset by default, and an installation that sets none of them behaves as before. Speakr is restarted after a change.

| Variable | Default | Meaning |
|---|---|---|
| `SSO_GROUPS_CLAIM` | `groups` | The claim that lists the groups of the user. See [How the claim is read](#how-the-claim-is-read). |
| `SSO_ALLOWED_GROUPS` | unset | Comma-separated groups. When set, an SSO sign-in is refused unless the claim holds at least one of them. |
| `SSO_ADMIN_GROUPS` | unset | Comma-separated groups whose members are administrators. When set, the admin right is given or taken away at each SSO sign-in. See [Administrators](#administrators). |
| `SSO_SCOPES` | `openid email profile` | The scopes of the authorization request, separated by spaces or commas. `openid` is always sent. An extra scope is added here for a provider that sends the group claim only for that scope. |

```
SSO_GROUPS_CLAIM=groups
SSO_ALLOWED_GROUPS=speakr-users,speakr-admins
SSO_ADMIN_GROUPS=speakr-admins
```

A group in `SSO_ADMIN_GROUPS` is not allowed to sign in by that alone. With `SSO_ALLOWED_GROUPS` set, the administrator groups are listed there too.

### How the claim is read

- The claim is looked up by its exact name first, so a namespaced claim such as `https://example.com/groups` is found. A name that is not a claim is then read as a path with dots: `realm_access.roles` is the `roles` entry of the `realm_access` claim.
- The claim is taken from the ID token. When a group rule is set and the ID token lacks the claim, the UserInfo endpoint is requested for it. The answer counts only when its `sub` is the `sub` of the ID token. When the request fails or the `sub` differs, the sign-in is refused: the groups are not read as empty. The refusal is recorded with the reason `sso_groups_unavailable`.
- The claim is a list of strings. A claim that is one string is read as one group and is never split at spaces or commas.
- Values are compared after spaces at both ends are removed.
- In `SSO_ALLOWED_GROUPS`, letter case is ignored: `Staff` matches `staff`. In `SSO_ADMIN_GROUPS`, upper and lower case must be exactly as in the claim. At some providers, people can create groups themselves, and a group `speakr-admins` can then exist next to `Speakr-Admins`. When a group differs from `SSO_ADMIN_GROUPS` only in letter case, a WARNING line is written to the Speakr log.
- The groups of a setting are separated by commas, so a group whose name has a comma cannot be listed.
- A missing claim is read as no group at all. With `SSO_ALLOWED_GROUPS`, the sign-in is refused, and with `SSO_ADMIN_GROUPS`, the user is not an administrator. In both cases, a line that names the missing claim is written to the Speakr log at WARNING level.

### What is refused

With `SSO_ALLOWED_GROUPS` set, the rule applies wherever an SSO identity is presented:

| Path | Result outside the groups |
|---|---|
| SSO sign-in in the browser | The sign-in page is shown with a message. No account is created, and no existing account is linked. |
| **Account > Sign-in & security > Link** | The account is not linked. |
| Native mobile app, sign-in through the server | The same check as in the browser. No sign-in code is given to the app. |
| [SSO access token](#api-access-with-sso-access-tokens) on the API | `401`, as for an invalid token. |
| `POST /api/v1/tokens/exchange` | `403` with `"code": "sso_group_not_allowed"`. A native mobile app that signs in at the provider itself uses this route. |

Each refusal is recorded in the [audit log](audit-log.md) as `auth.login.failed` with the reason `sso_group_not_allowed`.

!!! warning "Access tokens need the group claim too"
    With `SSO_ALLOWED_GROUPS` set, the access token of another app (Open WebUI, a mail client, the direct sign-in of a mobile app) must hold the group claim itself. No UserInfo request is made for such a token, so a token without the claim is refused with `401`, and the token exchange answers `403` with the code `sso_group_not_allowed`. Configure the provider to add the claim to the access tokens of each such app before you set `SSO_ALLOWED_GROUPS`. A refused token is named in the log with the missing claim.

A sign-in with a password is not checked against the groups. With `SSO_DISABLE_PASSWORD_LOGIN=true`, regular users sign in through SSO only, and the groups then decide who has access.

An account that exists already is not deleted or changed when its user leaves the groups. The next SSO sign-in is refused, and the recordings stay with the account.

### Administrators

With `SSO_ADMIN_GROUPS` set, the admin right is set at each SSO sign-in, in the browser and in the native mobile app through the server: a member of a listed group becomes an administrator, and every other user loses the admin right. A new account of a member is an administrator from its first sign-in.

- The admin right is never taken from the last administrator, nor from the account of `ADMIN_USERNAME` (the administrator that Speakr creates at the first start; when `ADMIN_EMAIL` is set, its address must match too). A warning is written to the log, and the account stays an administrator.
- A sign-in with a password changes nothing. An administrator who signs in with a password only, such as the account from `ADMIN_USERNAME`, is not affected and remains as emergency access.
- Linking an account under **Account > Sign-in & security** changes nothing. The rule applies at the next SSO sign-in of the linked account.
- An SSO access token and the token exchange never change the admin right of an existing account. An account that the token exchange creates (see [Accounts that do not exist yet](#accounts-that-do-not-exist-yet)) gets the admin right from the groups of the access token.
- A change made in **User Management** to an account that signs in with SSO lasts until the next SSO sign-in of that account.
- Each change is recorded in the audit log as `admin.user.role_changed` with `source` set to `sso_groups`.

### When membership is checked

Membership is checked at the sign-in, and for an SSO access token at each request. A browser session that is running and the API tokens of an account, including tokens from the token exchange and the token of the native mobile app, are not checked again. After a user is removed from a group at the provider, the session and the tokens keep working until the session ends or the tokens expire or are revoked. The same holds for the admin right, which changes at the next SSO sign-in.

Access is ended sooner in two cases:

- After a logout at the provider, the Speakr browser sessions of that sign-in are ended through [back-channel logout](#back-channel-logout).
- When the provider takes its users from an LDAP directory or Active Directory, and Speakr has LDAP sign-in on with the same directory, the [directory check](ldap-setup.md#directory-check) applies. An account is turned off when its entry is gone, disabled or expired in Active Directory, or outside `LDAP_ALLOWED_GROUPS`. The sessions of the account are ended, and its API tokens are refused. Only accounts that are linked to a directory entry are checked, that is, accounts that were used for an LDAP sign-in at least once.

### Microsoft Entra ID

The recommended setup uses app roles, because the `roles` claim holds readable names and has no limit that depends on the number of groups of a user.

1. In the Microsoft Entra admin center, open **App registrations**, the registration of Speakr, then **App roles**. Create one role for users and one for administrators, for example with the values `Speakr.User` and `Speakr.Admin`.
2. Open **Enterprise apps**, the application of Speakr, then **Users and groups**, and assign users or groups to the roles. Assigning a group needs a Microsoft Entra ID P1 license or higher.
3. Set the variables. The `roles` claim of the ID token holds the value of each assigned role.

    ```
    SSO_GROUPS_CLAIM=roles
    SSO_ALLOWED_GROUPS=Speakr.User,Speakr.Admin
    SSO_ADMIN_GROUPS=Speakr.Admin
    ```

The groups of the directory can be used directly instead:

1. In the registration of Speakr, open **Token configuration** and select **Add groups claim**. Select the group types. The claim must be in the ID token, because the UserInfo endpoint of Entra does not return groups.
2. By default, the `groups` claim holds the object ID of each group. `SSO_ALLOWED_GROUPS` and `SSO_ADMIN_GROUPS` then list object IDs, written exactly as they appear in the token.
3. Group names in place of object IDs are available for groups that are synchronized from an on-premises Active Directory (`sAMAccountName`). For groups that exist only in Entra, display names are sent only with the **Groups assigned to the application** option and the `cloud_displayname` property of the claim.

For a user in more than 200 groups, Entra leaves the `groups` claim out of the token and sends the `_claim_names` and `_claim_sources` claims in its place. Microsoft Graph is not queried by Speakr. Such a sign-in is refused, and `too many groups` is written to the log. This is avoided with app roles, or with the **Groups assigned to the application** option, which limits the claim to the groups that are assigned to the application. That option needs a P1 license, and only direct members of an assigned group are counted.

For [SSO access tokens](#entra-id-with-open-webui), the access token for the Speakr API must hold the same claim.

### Keycloak

No group claim is sent by default.

- **Groups.** Add a protocol mapper of the type **Group Membership** to the client of Speakr, with the claim name `groups`, and have it add the claim to the ID token. With **Full group path** on, each value is a path such as `/staff/admins`, and the path is written in `SSO_ALLOWED_GROUPS` with its leading slash. With it off, each value is the name of the group alone, such as `admins`.
- **Realm roles.** Set `SSO_GROUPS_CLAIM=realm_access.roles`. The built-in mapper adds realm roles to the access token only, so the **realm roles** mapper of the `roles` client scope is changed to add the claim to the ID token as well. Client roles are in `resource_access.<client-id>.roles`.

### Authentik

The default `profile` scope mapping returns the names of the groups of the user in the `groups` claim, so no extra scope is needed. The default values of `SSO_GROUPS_CLAIM` and `SSO_SCOPES` apply.

### Authelia

The `groups` claim belongs to the `groups` scope. Add the scope to the request, and allow it for the client of Speakr in the Authelia configuration:

```
SSO_SCOPES=openid email profile groups
```

By default, Authelia makes the claim available at the UserInfo endpoint and not in the ID token. The claim is read from there.

## PKCE

Speakr sends a PKCE code challenge (`S256`, RFC 7636) with every authorization request and the matching verifier at the token exchange. Nothing needs to be configured for it. Providers that enforce PKCE for confidential clients, such as kanidm in its default mode, accept the login; providers that ignore PKCE are unaffected.

## Security note

When a user logs in via SSO with an email that matches an existing Speakr account, the accounts are automatically linked. This is convenient for most setups but relies on trusting your IdP to provide accurate email information.

For self-hosted deployments where you control both Speakr and the IdP, this is generally not a concern. If you're using an IdP where users can set unverified email addresses, be aware that this could allow account linking without email ownership verification.

This is closed off by default: `SSO_REQUIRE_VERIFIED_EMAIL` defaults to `true`. An SSO login whose `email_verified` claim is not true is refused before the email is used to link to (or provision) a local account, so a malicious or misconfigured IdP cannot take over an account by asserting its address. The claim is accepted as either a boolean or the string `"true"`. Users already linked by SSO subject are unaffected and keep signing in even if the IdP omits the claim.

If your IdP does not send an `email_verified` claim and you trust it, set `SSO_REQUIRE_VERIFIED_EMAIL=false` to restore the previous behavior; otherwise all email-bearing logins from that IdP are rejected. When you opt out this way, a warning is logged at startup so the relaxed setting stays visible. You can also use `SSO_ALLOWED_DOMAINS` to restrict which email domains can authenticate.

> **Changed in v0.10.2-alpha:** `SSO_REQUIRE_VERIFIED_EMAIL` now defaults to `true` (previously `false`). Deployments whose IdP does not send `email_verified` must set it to `false` to keep the old behavior.

### First sign-in to an existing account

An account may have been registered with an email address by someone other than its owner. When an account is linked by its email address for the first time, all access from before the link is therefore removed: the password, every browser session, the API tokens, the push subscriptions and a connected calendar are deleted, and webhooks are turned off. Recordings, settings and shares stay. The user can set a new password with **Forgot password**.

Two kinds of account keep their earlier access: accounts whose email address was confirmed through a verification email from Speakr, and administrators.

The sign-in is refused, and nothing is changed, in these cases:

- The account is linked to another SSO identity. An account is identified by its subject together with its provider and issuer, so a subject from another provider or issuer is not accepted for it even when the email address is unverified. An exception is a sign-in from Microsoft Entra ID with the same tenant and object ID, which are unchanged when the app registration is replaced, provided the provider and issuer stay the same. For a move to another identity provider or issuer, set `SSO_RELINK_BY_EMAIL=true` until every user has signed in once, and remove it afterwards; the email address must still pass verification, and the issuer is updated. Accounts linked before the issuer was stored match by provider and get the issuer filled at their next sign-in.
- The account belongs to the LDAP directory and `LDAP_ENABLED` is `true`.

## Linking existing users

- In **Account > Sign-in & security**, click **Link {PROVIDER} account** while logged in.
- If the SSO subject is already linked to another user, the link is rejected.
- Linking stores the provider, issuer and subject of the sign-in. A sign-in without Microsoft Entra ID `tid` and `oid` claims removes an object ID left by an earlier link, so it cannot be used by access tokens of another provider.
- Linking and unlinking require a browser sign-in. A request with an API token gets `403`.

## Unlinking SSO

Users can unlink their SSO account from **Account > Sign-in & security** by clicking **Unlink {PROVIDER} account**. This removes the SSO association (provider, issuer, subject and any Entra object ID) while keeping the local account intact.

**Important:** Users who created their account via SSO (and have no password set) must first set a password before unlinking. Otherwise they would be locked out of their account.

## API Access With SSO Access Tokens

Apps that sign users in through the same OIDC provider as Speakr can call the Speakr API for a user with that user's access token from the provider. The user then has no Speakr API token to copy. Two uses are supported:

- A tool server connection that sends each user's own access token on every call, such as Open WebUI with the **System OAuth** connection type.
- An app that works in the background, such as a mail client that syncs on a schedule. A short-lived access token is not enough there, so the app exchanges the access token once for a normal Speakr API token at `POST /api/v1/tokens/exchange` and stores that token.

The feature is off by default. Eight settings control it. Each can be set in **System Settings** or in `.env` (see [Settings That Fall Back to .env](system-settings.md#settings-that-fall-back-to-env)), and a value saved in System Settings takes effect without a restart.

| Setting | Variable in `.env` | Default | Meaning |
|---|---|---|---|
| `sso_api_tokens_enabled` | `SSO_API_TOKENS_ENABLED` | `false` | Turns the feature on. SSO must also be configured (`ENABLE_SSO=true` and `SSO_DISCOVERY_URL`). |
| `sso_api_allowed_clients` | `SSO_API_ALLOWED_CLIENTS` | empty | Comma-separated OIDC client IDs of the apps whose access tokens are accepted. How the client of a token is found is described under [How an access token is checked](#how-an-access-token-is-checked). Empty means that no access token is accepted. |
| `sso_api_exchange_clients` | `SSO_API_EXCHANGE_CLIENTS` | empty | Comma-separated OIDC client IDs whose access tokens may be exchanged for API tokens. A client must also be in `sso_api_allowed_clients`. Empty means that no exchange is allowed, and an exchange request gets `403` with `"code": "sso_exchange_not_allowed"`. Add only apps that sync in the background. |
| `sso_api_scopes` | `SSO_API_SCOPES` | `read` | Comma-separated [scopes](../user-guide/api-tokens.md#scopes) that a request with an SSO access token has. A token created through the exchange may have these scopes and no others. `full` is not accepted here, and unknown names are ignored. |
| `sso_api_client_names` | `SSO_API_CLIENT_NAMES` | empty | Display names for client IDs, as `client_id=Name` pairs separated by commas or new lines, for example `abc123=Open WebUI`. The name is shown in **Account settings > API tokens** for a token created through the exchange. Malformed pairs are ignored, and a name is cut to 60 characters. |
| `sso_api_client_scopes` | `SSO_API_CLIENT_SCOPES` | empty | Scope limits per client ID, as `client_id=scope1 scope2` pairs separated by commas or new lines. The scopes of a pair are separated by spaces, `+` or `\|`. See [Scopes per app](#scopes-per-app). |
| `sso_api_exchange_provisioning` | `SSO_API_EXCHANGE_PROVISIONING` | `false` | Creates the Speakr account of a person at the token exchange, when the person has none yet. See [Accounts that do not exist yet](#accounts-that-do-not-exist-yet). |
| `sso_api_subject_claim` | `SSO_API_SUBJECT_CLAIM` | `sub` | The claim of an access token by which the user is found: `sub` or `oid`. With `oid`, a token whose `sub` matches no account is matched by its `tid` and `oid` claims. Set `oid` for Microsoft Entra ID, as described in [Entra ID with Open WebUI](#entra-id-with-open-webui). Any other value is read as `sub`. |

`sso_api_scopes` applies to every allowed client that `sso_api_client_scopes` does not list. Give it the largest set that any of those apps needs.

A tool server such as Open WebUI belongs in `sso_api_allowed_clients` only, never in `sso_api_exchange_clients`. A model that calls tools on a user's behalf can then never create a stored token, even when text in a recording tries to make it do so. For the same reason, `POST /api/v1/tokens/exchange` is not listed in `/api/v1/openapi.json`, so a tool list built from that document does not contain it.

### Scopes per app

With `sso_api_client_scopes`, the scopes of single apps are narrowed. A listed client gets the scopes of its pair that are also in `sso_api_scopes`, so `sso_api_scopes` stays the outer limit for every app. A client that is not listed keeps `sso_api_scopes`. The limit applies to each request made with an access token of that app, and to the exchange: the scopes requested there must be within the limit of the exchanging client, and a token from a request without `scopes` is given every scope within that limit.

Unknown scope names are ignored, and `full` and `voice` are never granted: neither `sso_api_scopes` nor `sso_api_client_scopes` gives an SSO access token or an exchanged token the `voice` scope of [voice identification](system-settings.md#voice-identification-through-the-api). A pair without `=` or without a client ID is ignored. A listed client that ends up with no scope, for example `abc123=` or `abc123=bogus`, is refused: its access tokens get the same `401` as an invalid token, and an exchange for it gets `400` with `"allowed_scopes": []`.

In the following example, an assistant tool server such as Open WebUI (client ID `owui-client`) is limited to `read`, and a mail app that syncs in the background (client ID `mail-client`) is given `read`, `write`, `upload`, `share` and `webhooks`. In `.env`:

```
SSO_API_SCOPES=read,write,upload,share,webhooks
SSO_API_CLIENT_SCOPES="owui-client=read, mail-client=read write upload share webhooks"
```

In **System Settings**, the same value is entered without the quotation marks.

The same pairs may also be written with `+` or `|`, for example `mail-client=read+write+upload`.

### Requirements for the provider

- Access tokens must be signed JWTs. Opaque access tokens, which only the provider can look up, are not supported, because no token introspection endpoint is called. Pocket ID, Keycloak and Authentik issue JWT access tokens. Google issues opaque access tokens and cannot be used for this.
- Pocket ID issues access tokens in the JWT profile of RFC 9068: the header has `typ: at+jwt`, the `client_id` claim holds the client ID of the app, and `aud` holds the granted audience, which is often only the issuer. Such tokens are matched by `client_id`, so Pocket ID works without any audience setting.
- The signing algorithm must be asymmetric: RS256, RS384, RS512, PS256, PS384, PS512, ES256, ES384, ES512 or EdDSA. A token signed with HS256 or another shared-secret algorithm, or not signed at all, is refused.
- The discovery document at `SSO_DISCOVERY_URL` must name the `issuer` and the `jwks_uri`.

No new client has to be registered in the provider for Speakr. The client IDs to allow are those of the other apps.

### How an access token is checked

Every check must pass:

1. The signature is verified with a key from the `jwks_uri` in the discovery document. The discovery document and the key set are kept for an hour. When a token names a key ID (`kid`) that the kept key set lacks, as happens after the provider rotates its keys, the key set is fetched again, at most once every 30 seconds. No address taken from the token itself is ever fetched.
2. `iss` equals the issuer in the discovery document. With `SSO_EXPECTED_ISSUER` set in `.env`, the discovery document must name that issuer, or every access token is refused. Without the setting, the issuer of the document is used as it is, and a warning is written to the log when it differs from the address of `SSO_DISCOVERY_URL`.
3. `exp` is in the future, and `nbf` and `iat` are not in the future. A clock difference of up to 60 seconds is allowed.
4. The client of the token is in `sso_api_allowed_clients`. For a token whose header has `typ` set to `at+jwt` or `application/at+jwt` (RFC 9068), the client is the `client_id` claim, which is then required; `aud` and `azp` are not used. For any other JWT, the client is named by `aud` (a string or a list) or `azp`, and a token that carries `nonce` or `at_hash` is refused, because those claims mark an ID token. When such a token names more than one allowed client, the client is `azp` if `azp` is allowed, else the first allowed entry of `aud`. The scopes and the permission to exchange are those of that one client: another client that is only listed in `aud` adds nothing.
5. `sub` equals the SSO subject of an existing, active Speakr account, and that account is linked to the configured provider (`SSO_PROVIDER_NAME`) and to the issuer of the token. The subject, provider and issuer are stored when the user signs in to Speakr with SSO or links SSO under **Account > Sign-in & security**. An account from before the issuer was stored matches by provider and gets the issuer filled at its next SSO sign-in. The email address is never used to find an account. When no account matches the subject for that provider and issuer, the token is refused, as described in [Accounts that do not exist yet](#accounts-that-do-not-exist-yet).

    With `sso_api_subject_claim` set to `oid`, a token whose `sub` matches no account is matched by its `tid` and `oid` claims. Both claims must equal the tenant ID and object ID that were stored at the last SSO sign-in to Speakr, and the account must still be linked to the same provider and issuer. The claims are stored only when the ID token of the sign-in has both claims, as with Microsoft Entra ID; a later sign-in or link without them clears the stored object ID.

While `REGISTRATION_REQUIRES_APPROVAL` is on, the access token of an account that is pending administrator approval is refused like an invalid token (`401`) and cannot be exchanged for an API token.

With `SSO_ALLOWED_GROUPS` set, the token must also hold the group claim with at least one allowed group, as described in [What is refused](#what-is-refused).

A token that fails any check gets the same `401` answer as an invalid API token. The reason is written to the Speakr log at INFO level, without the token.

A request with an SSO access token is treated like a request with an API token that has the scopes in `sso_api_scopes`. The same scope checks and rate limits apply. The rate limits count per user, and the account budget is shared with the user's API tokens. Such a request does not count as a browser sign-in. The token is accepted only in the `Authorization: Bearer` header, never in `?token=`.

### Accounts that do not exist yet

By default, a Speakr account is created only when a person signs in to Speakr with SSO, under the rules of `SSO_AUTO_REGISTER`. A valid access token for a person who has no Speakr account is refused. On the exchange, the refusal has its own code. On every other route, the answer is the same `401` as for an invalid token, and the reason is written to the log at INFO level.

With `sso_api_exchange_provisioning` on, the token exchange creates the account instead, as a first SSO sign-in to Speakr would. In a suite of apps on one provider, a person who signs in to the mail app is then connected to Speakr without a separate Speakr sign-in. The account is created only at `POST /api/v1/tokens/exchange`, for a client in `sso_api_exchange_clients`, and only when every condition below holds:

- SSO is on, `SSO_AUTO_REGISTER` is on, and the access token passes every check of [How an access token is checked](#how-an-access-token-is-checked).
- The token was issued to the client that asks for the exchange: its `azp` or `client_id` claim, when present, is that client. When a token was issued to another app and the client is only listed in `aud`, no account is created, and the answer is `sso_registration_closed`.
- With `SSO_ALLOWED_GROUPS` set, the groups claim of the access token holds one of the groups. The groups are read from the access token only.
- The token has an `email` claim, and with `SSO_REQUIRE_VERIFIED_EMAIL=true` (the default) an `email_verified` claim that is true. When the token lacks the email, the name, the username or the verification, Speakr requests them from the UserInfo endpoint of the provider with the same access token. The answer counts only when its `sub` is the subject of the token. Claims of the token are never replaced by claims of the answer. When the token has an email address, the `email_verified` claim of the UserInfo answer counts only when the answer has the same address.
- The domain of the email address is allowed by `SSO_ALLOWED_DOMAINS`.
- No Speakr account has this email address, or the Microsoft Entra ID object ID of the token. An existing account is never linked at the exchange, whatever the account is linked to.

The new account stores the provider, issuer and subject of the token, and the tenant ID and object ID of Microsoft Entra ID when the token has `tid` and `oid`. The default quota and the defaults for new users apply, and the admin right is taken from `SSO_ADMIN_GROUPS`. The creation is recorded in the [audit log](audit-log.md) as `auth.sso.provisioned` with the client ID. With `REGISTRATION_REQUIRES_APPROVAL=true`, the account is created pending, no API token is given, and the exchange is refused until an administrator approves the account.

The refusals of the exchange:

| Status | `code` | Meaning |
|---|---|---|
| `403` | `sso_registration_closed` | No account has this subject, and accounts are not created at the exchange (`sso_api_exchange_provisioning` or `SSO_AUTO_REGISTER` is off, or the token was issued to another app). The person signs in to Speakr once with SSO. |
| `403` | `sso_exchange_not_allowed` | The client of the token may not exchange. |
| `409` | `sso_link_required` | An account with the email address of the token (or of the UserInfo answer) exists and is not linked to this subject. The person signs in to Speakr once with SSO, which links the account through the usual rules. With account creation on, this is also the answer when an account has the Microsoft Entra ID object ID of the token. In that case, set `SSO_API_SUBJECT_CLAIM=oid`. |
| `403` | `sso_group_not_allowed` | Account creation only: the token holds none of `SSO_ALLOWED_GROUPS`. |
| `403` | `sso_email_missing` | Account creation only: neither the token nor the UserInfo answer has an email address. |
| `403` | `sso_email_not_verified` | Account creation only: the email address is not verified. |
| `403` | `sso_domain_not_allowed` | Account creation only: the domain of the email address is not in `SSO_ALLOWED_DOMAINS`. |
| `403` | `sso_approval_pending` | The account waits for the approval of an administrator. |
| `502` | `sso_userinfo_failed` | Account creation only: the UserInfo endpoint did not answer, or its `sub` is not the subject of the token, and the email address or its verification is missing from the token. |

Each refusal of an account creation is recorded as `auth.login.failed` with `method` set to `sso_token` and the code as the reason. With provisioning off, the `email` claim of the token only selects between `sso_link_required` and `sso_registration_closed`; an account is never linked and access is never granted because of this claim.

The answer of `GET /api/v1/sso/status` states whether the exchange is available and whether accounts are created at the exchange. Authentication is not required for this request (see [SSO Status](../user-guide/api-reference.md#sso-status)).

### Enabling it for Open WebUI

1. Make sure that Open WebUI and Speakr sign users in through the same provider, with the same issuer.
2. In the provider, look up the client ID of the Open WebUI client (the value of `OAUTH_CLIENT_ID` in Open WebUI).
3. In Speakr, open **System Settings** and set `sso_api_allowed_clients` to that client ID. Leave it out of `sso_api_exchange_clients`. Set `sso_api_scopes` to `read` for searching and reading, or to `read,process` if the model may also chat with a recording or start a summary. Then set `sso_api_tokens_enabled` to true.
4. In Open WebUI, add Speakr as a tool server with the **System OAuth** connection type, as described in [Open WebUI with SSO](../user-guide/api-reference.md#open-webui-with-sso).
5. Each user signs in to Speakr with SSO once, so that the account is created or linked.

### Entra ID with Open WebUI

With the default scopes `openid email profile`, the access token of Open WebUI is issued for Microsoft Graph. A Graph token cannot be verified outside Graph, so it is refused with `401`, and `nonce in the header, as in a Microsoft Graph access token` is written to the Speakr log. For a token that can be accepted, you expose an API on the app registration of Speakr and add its scope to the sign-in scopes of Open WebUI.

The steps assume that Speakr and Open WebUI have their own app registrations in the same tenant. If both use one app registration, follow the same steps with that registration.

1. In Speakr, use the v2.0 discovery URL of your tenant: `SSO_DISCOVERY_URL=https://login.microsoftonline.com/<tenant-id>/v2.0/.well-known/openid-configuration`. The `common` and `organizations` URLs do not work, because their issuer has a `{tenantid}` placeholder.
2. In the Microsoft Entra admin center, open **App registrations**, then the registration of Speakr, then **Expose an API**.
    - Next to **Application ID URI**, select **Add** and keep the suggested `api://<speakr-client-id>`.
    - Select **Add a scope**. Enter `access_as_user` as the name, select **Admins and users**, fill in the display names and descriptions, and save.
    - Under **Authorized client applications**, add the client ID of Open WebUI and select the `access_as_user` scope. Users then see no consent prompt for it.
3. In the same registration, open **Manifest** and set `requestedAccessTokenVersion` under `api` to `2`. In the older Azure AD Graph format of the manifest, the property is `accessTokenAcceptedVersion` at the top level. Save the manifest. With `null` or `1`, v1.0 tokens are issued. Their issuer is `https://sts.windows.net/<tenant-id>/`, which does not match the v2.0 discovery document, and `v1.0 access token` is written to the Speakr log.
4. In the app registration of Open WebUI, open **API permissions**, select **Add a permission**, then **My APIs**, the Speakr registration, **Delegated permissions** and `access_as_user`. Grant admin consent for the tenant if your tenant requires it.
5. In the environment of Open WebUI, add the scope of the Speakr API and `offline_access` to the scopes of the sign-in:

    ```
    MICROSOFT_OAUTH_SCOPE=openid email profile offline_access api://<speakr-client-id>/access_as_user
    OAUTH_REFRESH_TOKEN_INCLUDE_SCOPE=true
    ```

    For a sign-in through the generic OIDC settings (`OPENID_PROVIDER_URL`), set `OAUTH_SCOPES` to the same value. Each access token is issued for one API only, so the list may hold the scopes of one API, besides `openid`, `email`, `profile` and `offline_access`. With `offline_access`, a refresh token is issued, and the access token is renewed after about an hour without a new sign-in. With `OAUTH_REFRESH_TOKEN_INCLUDE_SCOPE=true`, the same scopes are requested at each renewal. Restart Open WebUI. Each user then signs out of Open WebUI and signs in again.
6. In Speakr, open **System Settings** and set these values:
    - `sso_api_allowed_clients`: the client ID of Open WebUI, which is the `azp` claim of the token. Do not add the client ID of Speakr. It is the `aud` claim of every token for the Speakr API, for any app.
    - `sso_api_subject_claim`: `oid`.
    - `sso_api_scopes`: `read`, or `read,process`.
    - `sso_api_tokens_enabled`: true.
7. Each user signs in to Speakr with Microsoft once after the upgrade to this version, so that the tenant ID and object ID are stored.
8. In Open WebUI, add Speakr as a tool server with the **System OAuth** connection type, as described in [Open WebUI with SSO](../user-guide/api-reference.md#open-webui-with-sso).

`sso_api_subject_claim` must be `oid` because of pairwise subjects. In Entra, each application is given its own `sub` for the same user, so the `sub` of an access token for the Speakr API can differ from the `sub` that was stored at the Speakr sign-in. The `oid` claim is the same for every application in a tenant, and `tid` is the tenant ID. The email address is still never used to find an account.

The access token of Open WebUI is now issued for the Speakr API, so it cannot be used for Microsoft Graph. The default profile picture is then shown in Open WebUI, because the picture is loaded from Graph. When the ID token of a user has no `email` claim, the Graph UserInfo endpoint is called with this token, and the sign-in to Open WebUI fails. You can add `email` as an optional claim of the ID token under **Token configuration** in the registration of Open WebUI.

### Enabling it for an app that syncs in the background

1. In the provider, look up the client ID of the app.
2. In Speakr, add that client ID to `sso_api_allowed_clients`, separated by a comma from any other client ID, and to `sso_api_exchange_clients`. Make sure that `sso_api_scopes` holds every scope the app asks for, for example `read,write,upload`. Set `sso_api_tokens_enabled` to true.
3. The app sends the user's access token once to `POST /api/v1/tokens/exchange` (see [Token Exchange](../user-guide/api-reference.md#token-exchange)) and stores the API token it receives.
4. Each user signs in to Speakr with SSO once, so that the account is created or linked. With `sso_api_exchange_provisioning` on, the account of a person without one is created at the exchange instead.

A token created this way appears in the user's **Account settings > API tokens** with the note **Created through SSO by** and the name of the app from `sso_api_client_names`, or its client ID when no name is set. It counts toward the per-account token limit, and the user can revoke it there like any other token. Turning the feature off stops access with SSO access tokens and further exchanges. Tokens created earlier through the exchange keep working until they expire or are revoked.

### Speakr and Mailr on one provider

Mailr connects the Speakr account of a person when the person signs in to Mailr with SSO. For that, both apps sign in through the same provider, with the same issuer, and each has its own client at the provider.

In the provider:

- The access tokens of the Mailr client hold the groups claim when Speakr uses `SSO_ALLOWED_GROUPS` (for Keycloak, a group membership mapper with **Add to access token** on).
- The access tokens of the Mailr client are accepted at the UserInfo endpoint of the provider, when Speakr creates accounts at the exchange. The `openid` scope, which is required for the UserInfo endpoint at most providers, is requested by Mailr.
- The back-channel logout URL of the Speakr client is `https://<speakr>/auth/sso/backchannel-logout` (see [Back-channel logout](#back-channel-logout)).

In Speakr (**System Settings**, or `.env`):

```
SSO_API_TOKENS_ENABLED=true
SSO_API_ALLOWED_CLIENTS=<mailr-client-id>
SSO_API_EXCHANGE_CLIENTS=<mailr-client-id>
SSO_API_CLIENT_NAMES=<mailr-client-id>=Mailr
SSO_API_SCOPES=read,write,upload
SSO_API_EXCHANGE_PROVISIONING=true
```

In Mailr, under **Admin > Integrations > Speakr**, enter the address of Speakr, turn on **Connect Speakr when people sign in**, and select **Check**. The result states whether the exchange is on, whether accounts are created at the exchange and whether the Mailr client is allowed.

The lists of allowed groups of both apps are compared without letter case, and both apply the same rules to a claim that is missing or that is one string. When both apps also read the same LDAP directory or Active Directory, both turn off accounts whose entry is gone or outside the allowed groups (see [Directory check](ldap-setup.md#directory-check)).

## Back-channel logout

[OpenID Connect Back-Channel Logout 1.0](https://openid.net/specs/openid-connect-backchannel-1_0.html) is supported at `POST /auth/sso/backchannel-logout`. The route is on whenever SSO is on. Enter `https://<speakr>/auth/sso/backchannel-logout` as the back-channel logout URL of the Speakr client at the provider (in Keycloak: **Clients > speakr > Settings > Logout settings**, with **Backchannel logout session required** on).

When a person signs out at the provider, or an administrator ends the sessions of a person there, a signed logout token is sent to Speakr by the provider:

- With a `sid` claim, the Speakr browser sessions that were started with that SSO session are ended, also when **Remember me** was ticked.
- With a `sub` claim and no `sid`, every browser session of that account is ended.

A browser session that was started with SSO is also ended when the account was unlinked from SSO in the meantime.

API tokens, including tokens from the token exchange, remain valid. To revoke these tokens, use **Account settings > API tokens** or **Admin > Users**.

The token is accepted only when it is signed with an asymmetric algorithm by a key of the provider, its issuer is the issuer of the provider, its audience includes `SSO_CLIENT_ID`, `iat` is at most ten minutes old, an `exp` claim has not passed, the `events` claim holds `http://schemas.openid.net/event/backchannel-logout`, and it has no `nonce`. The answer is `200` for an accepted token, also when no session matches, and `400` otherwise. Each logout that ends sessions is recorded in the [audit log](audit-log.md) as `auth.sso.backchannel_logout`.

Browser sessions that were started before the upgrade to this version are not tied to an SSO session, so they are not ended by a logout token with a `sid`. They are ended by a logout token with a `sub` and no `sid`.

## Native Mobile Apps

A native app learns how to sign in from `GET /api/v1/auth/native-config`. Two modes exist:

- **Server-mediated PKCE** (`server_pkce`), the default whenever SSO is enabled. The app runs the PKCE flow in the browser through Speakr and sends the resulting code to `POST /api/v1/auth/sso/exchange-code`, which answers with an API token for the account. This works out of the box; setting `SSO_NATIVE_SERVER_FLOW=false` refuses the exchange route with a 403.
- **Direct OIDC** (`direct_oidc`). The app signs in with the identity provider directly, using the public client ID and discovery URL that `native-config` reports. This mode is reported only when `SSO_NATIVE_CLIENT_ID` is set, a discovery URL is configured, and the SSO token exchange is available (see [API Access With SSO Access Tokens](#api-access-with-sso-access-tokens): `sso_api_tokens_enabled` on and `sso_api_exchange_clients` not empty). When a prerequisite is missing, `native-config` falls back to the server-mediated mode.

| Variable | Default | Meaning |
|----------|---------|---------|
| `SSO_NATIVE_CLIENT_ID` | unset | OIDC public client ID for direct native sign-in. |
| `SSO_NATIVE_SERVER_FLOW` | `true` | Set to `false` to disable the server-mediated exchange route. |
| `SSO_NATIVE_ALLOW_DEBUG_REDIRECT` | `false` | Allows the debug build redirect scheme. Leave `false` in production; `true` only for debug builds. |

## Troubleshooting

- **Login fails immediately**: verify `SSO_DISCOVERY_URL`, client credentials, and that the redirect URI matches exactly.
- **User created without email**: some IdPs do not return `email`; user is created with a placeholder email based on `sub`.
- **Domain rejected**: confirm `SSO_ALLOWED_DOMAINS` and that the IdP returns an `email` claim.
- **Sign-in refused because of the group**: the Speakr log names the reason at WARNING level (`SSO sign-in refused for subject ...`): a missing claim, or no value of the claim in `SSO_ALLOWED_GROUPS`. With `LOG_LEVEL=DEBUG`, the values of the claim are listed, which shows the exact form in which the provider sends them. See [Access and Administrators From Groups](#access-and-administrators-from-groups).
- **Already linked**: ensure each SSO subject is unique; users can unlink from Account settings to re-link to a different account.
- **An app gets 401 with an SSO access token**: the Speakr log names the failed check at INFO level (`SSO access token refused: ...`). The usual causes are a client ID missing from `sso_api_allowed_clients`, an opaque access token, a user who has never signed in to Speakr with SSO, or a different issuer for the app and for Speakr. With Microsoft Entra ID, see [Entra ID with Open WebUI](#entra-id-with-open-webui) for a Graph token (`nonce in the header`), a v1.0 token (`v1.0 access token`), and a pairwise `sub` (`no user is linked to this subject`).

