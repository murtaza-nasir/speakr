# API Tokens

API tokens enable programmatic access to your Speakr instance, allowing you to integrate with automation tools like n8n, Zapier, Make, or custom scripts. Each token is tied to your user account. A token can have full access, the same as logging in through the web interface, or only the scopes you choose.

## Overview

API tokens are personal access tokens that authenticate API requests on your behalf. They're perfect for:

- **Automation workflows** - Trigger transcriptions from n8n, Zapier, or Make
- **Custom scripts** - Build integrations with your existing tools
- **CI/CD pipelines** - Automate audio processing in development workflows
- **Mobile apps** - Access your recordings from custom applications

!!! warning "Security Notice"
    Treat API tokens like passwords. A full-access token can do everything you can do in the web interface. Never share tokens publicly, commit them to version control, or expose them in client-side code.

## Creating a Token

1. Navigate to **Account settings** → **API tokens** tab
2. Click **Create token**
3. Enter a descriptive name (e.g., "n8n automation", "CLI access")
4. Choose an expiration period. The form is set to **90 days** by default:
    - **7 days**, **30 days**, **90 days**, **1 year** - Token automatically expires
    - **Never expires** - Token remains valid until manually revoked
5. Choose the access the token needs (see [Scopes](#scopes)):
    - **Read only** - reads recordings and their content
    - **Integration** - read, write and upload
    - **Recorder** - upload only
    - **Full access** - everything, including deleting, sharing and webhooks
    - **Custom** - any set of scopes
6. For a token that can upload, optionally choose the tags and the folder of its uploads (see [Tags and Folder for Uploads](#tags-and-folder-for-uploads))
7. Click **Create token**

!!! important "Save Your Token"
    The token value is only shown once after creation. Copy it immediately and store it securely. If you lose it, you'll need to create a new token.

## Scopes

A token with scopes can call only the API v1 routes those scopes cover. The scope each route needs is listed in the [API Reference](api-reference.md) and in `/api/v1/openapi.json` (`x-required-scopes`). Fetched with a scoped token, `/api/v1/openapi.json` lists only the routes that token may call.

| Scope | Allows |
|-------|--------|
| `read` | Every GET under `/api/v1` except webhook management: recordings, transcripts, summaries, notes, events, speakers, tags, folders, statistics, audio download |
| `write` | Editing recordings, notes and summaries; adding and removing tags; creating and editing tags, folders and speakers; assigning speakers |
| `upload` | `POST /recordings/upload` and the ASR Voice Recorder upload |
| `process` | Requests that use model or GPU time: transcribe, summarize, regenerate title, identify speakers, chat |
| `share` | Creating, listing and revoking shares; turning on sharing for a group tag or folder |
| `delete` | Deleting recordings, audio, tags, folders and speakers; merging speakers; clearing voice data; setting or shortening the retention period of a tag, and ending the deletion protection of a tag or folder |
| `webhooks` | Everything under `/api/v1/webhooks` |
| `account` | Account settings under `/api/v1/settings`, and the tokens of the account under `/api/v1/tokens` |
| `voice` | [Identify Voices](api-reference.md#identify-voices): send voice embeddings and get the name of the matching speaker. Not part of full access. |

- **Existing tokens have full access.** Tokens created before scopes existed, and tokens created through the API without `scopes`, keep full access. The token list shows them as **Full access**.
- **A token cannot create a token with more access than it has.** When `POST /api/v1/tokens` is called with a scoped token, `scopes` is required and must be within the scopes of that token; otherwise the answer is `403` with `"code": "token_scopes_exceed_token"` and the allowed scopes in `allowed_scopes`. When the calling token expires, the new token must expire no later; otherwise the answer is `403` with `"code": "token_expiry_exceeds_token"`. Tokens created in **Account settings** are not limited in this way.
- **Scoped tokens work only in a header.** A scoped token sent as `?token=` gets `401`. A full-access token is accepted in the query parameter on `GET` requests only, and only when an administrator has turned the deprecated query parameter on.
- **Scoped tokens work only on API v1.** Web-interface routes, token management and every route without a declared scope refuse a scoped token with `403`.
- **Scopes can be narrowed, never widened.** `PATCH /api/tokens/{id}` with a smaller `scopes` list removes scopes from a token. A token that needs more scopes needs a new token.
- **Changes to the sign-in of an account.** Linking or unlinking SSO, setting a password, changing an email address, changing the username of the bootstrap administrator and giving the administrator right require a browser sign-in. With a token of any scope the answer is `403` with `"code": "browser_session_required"`.
- **Revocation at a password reset.** All API tokens of an account are revoked when its password is reset by email or set by an administrator. For a normal password change this is an option in the dialog.
- **Full access does not include `voice`.** Voice identification needs a token whose scope list names `voice`. The **Custom** access of the form offers the `voice` box only while the administrator has turned voice identification on for the server and for the account. Such a token is created in Account settings only: a request made with an API token cannot create one, an existing token cannot be given the scope, and an SSO access token never has it.
- A request a token is not allowed to make is refused before anything changes, with `403` and the code `insufficient_scope`.

To see the scopes of the token in use, call `GET /api/v1/tokens/current`.

!!! tip "Give each integration its own scoped, expiring token"
    An integration that only reads recordings needs **Read only**. A phone recorder needs **Recorder**. If such a token leaks, it cannot delete recordings, share them or change webhooks.

## Tags and Folder for Uploads

Tags and a folder can be set for each token with the `upload` scope or full access. Every recording that is uploaded with the token then gets these tags and is stored in this folder. With one token for each device, the recordings are sorted by device, without changes to the recording app.

The tags and the folder are chosen when the token is created. To change them later, click the tag icon on the card of the token. The folder is shown only when folders are turned on for the server.

- **Uploads.** The setting applies to `POST /api/v1/recordings/upload` and to the ASR Voice Recorder upload. Recordings that were uploaded before are not changed.
- **Tags and folder in the request.** Tags in the request come first, followed by the tags of the token. A folder in the request replaces the folder of the token.
- **Settings of the tags.** The language, prompts and other settings of a tag apply as for any upload. When several tags have the same setting, the first tag decides. The order is the order in which the tags are listed when they are saved.
- **Group tags and folders.** When recordings are shared through a group tag or group folder, the `share` scope or full access is required for the token.
- **Tags and folders that can no longer be used.** After you leave a group, the tags and folders of the group are left out. The recording is still uploaded, and the ids of these tags and folders are listed in `ignored` in the response.

In the API, the fields are `default_tag_ids` (at most 20 ids) and `default_folder_id` for `POST /api/tokens` and `PATCH /api/tokens/{id}`.

## Using Your Token

Speakr accepts tokens through multiple methods, giving you flexibility based on your integration needs.

### Authorization Header (Recommended)

The most secure and standard method:

```bash
curl -H "Authorization: Bearer YOUR_TOKEN_HERE" \
     https://your-speakr-instance.com/api/v1/recordings
```

### X-API-Token Header

Alternative header format:

```bash
curl -H "X-API-Token: YOUR_TOKEN_HERE" \
     https://your-speakr-instance.com/api/v1/recordings
```

### API-Token Header

Another alternative:

```bash
curl -H "API-Token: YOUR_TOKEN_HERE" \
     https://your-speakr-instance.com/api/v1/recordings
```

### Query Parameter (deprecated)

The `?token=` query parameter is deprecated and is off by default. A request that carries its token only in `?token=` is answered with `401` and the code `query_token_disabled`, on every method. A token is sent in a header, because a URL that contains a token can be recorded in proxy logs and browser history.

An administrator can turn the query parameter on again with the `api_query_tokens_enabled` setting (`API_QUERY_TOKENS_ENABLED=true`) while older clients are changed. It is then accepted only on `GET` requests and only with a full-access token. A request with any other method that carries the token only in the query string gets `401` with the code `query_token_read_only`, and every response to a request that uses `?token=` carries the header `Deprecation: true`:

```bash
curl "https://your-speakr-instance.com/api/v1/recordings?token=YOUR_TOKEN_HERE"
```

The query parameter will be removed in a later release.

## ASR Voice Recorder Integration

The Android **ASR Voice Recorder** app can automatically send each completed recording to Speakr through its webhook cloud service.

1. Create a token named something descriptive, such as **ASR Voice Recorder**.
2. Choose the **Recorder** access (the `upload` scope only), and an expiration that matches how long the phone will be used.
3. In ASR Voice Recorder, add a webhook destination with this URL:

   ```text
   https://speakr.example.com/api/v1/integrations/asr-voice-recorder/upload
   ```

4. Paste the Speakr token into ASR's **Secret** field.
5. Save the destination. Speakr accepts ASR's authenticated connection test without creating a recording.
6. Record a short test and confirm the recording appears in the token owner's Speakr library.

The integration stores ASR's note as Speakr notes, preserves the supplied recording date, measures the media duration itself, and returns HTTP 200 so ASR marks the connection test or completed delivery successful. Safe retries of the same completed file reuse the existing Speakr recording.

!!! warning "Dedicated token strongly recommended"
    ASR stores the token on the Android device. Use a separate expiring token with only the `upload` scope for this integration. A full-access token on the phone would allow deleting and sharing recordings. Revoke it immediately if the phone is lost, the recorder is uninstalled, or the integration is no longer used. Never place the real token in screenshots, support posts, configuration examples, or source control.

This endpoint is intentionally different from normal API authentication: ASR sends the token in its multipart `secret` field because it cannot add a Bearer or API-token header. Session cookies and normal API headers do not substitute for the Secret field.

## Available API Endpoints

Speakr provides a comprehensive REST API with endpoints for recordings, tags, speakers, processing operations, and more.

!!! tip "Full API Documentation"
    See the complete [API Reference](api-reference.md) for all endpoints, parameters, and examples. You can also access interactive documentation at `/api/v1/docs` on your instance.

**Quick reference of common endpoints:**

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/v1/stats` | GET | Dashboard statistics (gethomepage.dev compatible) |
| `/api/v1/recordings` | GET | List recordings with filtering and pagination |
| `/api/v1/recordings/<id>` | GET | Get recording details |
| `/api/v1/recordings/<id>/transcript` | GET | Get transcript (json, text, srt, vtt) |
| `/api/v1/recordings/<id>/summary` | GET | Get AI-generated summary |
| `/api/v1/recordings/<id>/transcribe` | POST | Queue transcription |
| `/api/v1/recordings/<id>/summarize` | POST | Queue summarization |
| `/api/v1/integrations/asr-voice-recorder/upload` | POST | Receive a completed ASR Voice Recorder file |
| `/api/v1/tags` | GET | List your tags |
| `/api/v1/speakers` | GET | List your speakers |
| `/api/v1/users/me` | GET | Get the current user's profile and group memberships |
| `/api/v1/folders` | GET / POST | List or create folders (requires folders enabled) |
| `/api/v1/transcription` | GET | Discover the active transcription connector and selectable models |
| `/api/v1/webhooks` | GET / POST | List or create event webhooks |
| `/api/v1/tokens/current` | GET | The token in use and its scopes |
| `/api/v1/capabilities` | GET | Features this instance supports |

### Example: List Recordings

```bash
curl -H "Authorization: Bearer YOUR_TOKEN_HERE" \
     "https://your-speakr-instance.com/api/v1/recordings?page=1&per_page=25"
```

Response:
```json
{
  "pagination": {
    "page": 1,
    "per_page": 25,
    "total": 42,
    "total_pages": 2,
    "has_next": true,
    "has_prev": false
  },
  "recordings": [
    {
      "id": 123,
      "title": "Team Meeting Notes",
      "status": "COMPLETED",
      "created_at": "Nov 27, 2025, 2:30:00 PM",
      "tags": [...]
    }
  ]
}
```

## Managing Tokens

### Viewing Active Tokens

The API Tokens tab shows all your active tokens with:

- **Name** - The descriptive name you assigned
- **Access** - Full access, or the token's scopes
- **Status** - Active, expired, or revoked
- **Created date** - When the token was created
- **Last used** - When the token was last used for authentication
- **Expiration** - When the token will expire (if set)
- **Created through SSO by** - For a token that an app created through the SSO token exchange, the client ID of that app (see [Tokens From Single Sign-On](#tokens-from-single-sign-on))

### Revoking Tokens

An app can also revoke the token it holds with `DELETE /api/v1/tokens/current` (see [API Reference](api-reference.md#revoke-the-current-token)).

Click the trash icon next to any token to revoke it immediately. Revoked tokens:

- Stop working instantly
- Cannot be restored
- Should be replaced with a new token if needed

!!! tip "Best Practice"
    Revoke tokens you no longer need. If you suspect a token has been compromised, revoke it immediately and create a new one.

## Tokens From Single Sign-On

When the administrator turns this on, an app that signs you in through the same single sign-on (SSO) provider as Speakr can reach your recordings without a token that you copy. Two kinds of app use it:

- An app that sends your SSO access token with each request, such as Open WebUI. Nothing appears in your token list. The access is limited to the scopes the administrator sets, and it lasts as long as the app holds a valid access token for you.
- An app that works in the background, such as a mail client. The app exchanges your SSO access token once for an API token. That token appears in your token list under the name the app gave it, with the note **Created through SSO by** and the app's client ID. You revoke it like any other token, and the app loses access at once.

Your Speakr account must be linked to your SSO identity first. Sign in to Speakr with SSO once, or link your provider account under **Account settings** → **Sign-in & security**.

## Limits

By default an account can hold up to 10 active tokens. Revoked and expired tokens do not count, and revoking a token frees its slot at once. Creating a token beyond the limit gives `409` with `"code": "token_limit_reached"`.

Requests made with a token are held by a limit for the token and by a limit for the whole account, both counted per endpoint, so spreading work over more tokens adds no throughput on an endpoint. [Rate Limits](api-reference.md#rate-limits) lists the values.

Administrators set these limits with environment variables:

| Variable | Default | Meaning |
|----------|---------|---------|
| `API_MAX_TOKENS_PER_USER` | `10` | Active tokens per account; `0` means no limit. Tokens above a lowered limit keep working. |
| `API_TOKEN_RATE_LIMIT_READ`, `API_TOKEN_RATE_LIMIT_WRITE`, `API_TOKEN_RATE_LIMIT_PROCESS`, `API_TOKEN_RATE_LIMIT_VOICE` | `120 per minute`, `30 per minute`, `10 per minute`, `20 per minute` | Budget of each token, per endpoint. |
| `API_USER_RATE_LIMIT_READ`, `API_USER_RATE_LIMIT_WRITE`, `API_USER_RATE_LIMIT_PROCESS`, `API_USER_RATE_LIMIT_VOICE` | Twice the token limit of the same kind | Budget that all tokens of an account share, per endpoint. |
| `RATELIMIT_STORAGE_URI` | Memory of each worker process | Shared storage for the counters, such as a Redis server at `redis://redis:6379/0` (see [Rate Limits](api-reference.md#rate-limits)). Without it, the counts of the three worker processes of the standard image are kept separately, so each limit is in effect up to about three times its value. |

## Security Best Practices

### Do's

- ✅ Use descriptive names to track token purposes
- ✅ Set expiration dates for temporary integrations
- ✅ Revoke unused tokens promptly
- ✅ Store tokens in secure credential managers
- ✅ Use environment variables in scripts

### Don'ts

- ❌ Share tokens with others (create separate tokens per user)
- ❌ Commit tokens to version control
- ❌ Include tokens in client-side JavaScript
- ❌ Use the same token for multiple purposes
- ❌ Log full token values in application logs

## Integration Examples

### n8n Workflow

In n8n, use the HTTP Request node with:

- **Authentication**: Header Auth
- **Name**: `Authorization`
- **Value**: `Bearer YOUR_TOKEN_HERE`

### Python Script

```python
import requests

TOKEN = "YOUR_TOKEN_HERE"
BASE_URL = "https://your-speakr-instance.com"

headers = {"Authorization": f"Bearer {TOKEN}"}

# List recordings
response = requests.get(f"{BASE_URL}/api/v1/recordings", headers=headers)
recordings = response.json()["recordings"]

for recording in recordings:
    print(f"{recording['id']}: {recording['title']}")
```

### Shell Script

```bash
#!/bin/bash
TOKEN="YOUR_TOKEN_HERE"
BASE_URL="https://your-speakr-instance.com"

# Get all recordings
curl -s -H "Authorization: Bearer $TOKEN" \
     "$BASE_URL/api/v1/recordings" | jq '.recordings[].title'
```

## Troubleshooting

### Token Not Working

1. **Check token value** - Ensure you copied the complete token without extra spaces
2. **Verify header format** - The Bearer prefix requires a space: `Bearer TOKEN`
3. **Check expiration** - Expired tokens silently fail authentication
4. **Verify endpoint** - Ensure you're using the correct URL

### 401 Unauthorized

- Token may be expired or revoked
- Check the token is being sent correctly
- Verify the endpoint requires authentication

### 403 Forbidden

- Token is valid but you don't have permission for that resource
- Check if the recording belongs to your account
- With `"code": "insufficient_scope"`, the token lacks a scope the route needs. The answer lists `required_scopes` and the token's own `token_scopes`. Create a token with the missing scope.

### 409 Conflict When Creating a Token

- With `"code": "token_limit_reached"`, the account already holds the maximum number of active tokens (`API_MAX_TOKENS_PER_USER`, default 10; `0` means no limit). Revoked and expired tokens do not count. Revoke a token you no longer use, and the slot is free at once. Tokens created before an administrator lowered the limit keep working.

### 429 Too Many Requests

- With `"code": "token_rate_limit_exceeded"`, the token sent more requests than its own limit allows. With `"code": "account_rate_limit_exceeded"`, all tokens of the account together reached the account limit on that endpoint, and another token does not help (see [Rate Limits](api-reference.md#rate-limits)). Wait the number of seconds in the `Retry-After` header.

---

Next: Return to [Account Settings](settings.md) →
