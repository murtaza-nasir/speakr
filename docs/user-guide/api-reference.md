# API Reference

Speakr provides a comprehensive REST API (v1) for automation tools, dashboard widgets, and custom integrations. This reference documents all available endpoints.

!!! tip "Interactive Documentation"
    Access the interactive Swagger UI documentation at `/api/v1/docs` on your Speakr instance. You can test endpoints directly from your browser.

## Base URL

All API v1 endpoints are prefixed with `/api/v1`:

```
https://your-speakr-instance.com/api/v1/
```

## Authentication

All endpoints require authentication, except the API description and the interactive API docs. See [API Tokens](api-tokens.md) for details on creating and managing tokens.

=== "Bearer Token (Recommended)"
    ```bash
    curl -H "Authorization: Bearer YOUR_TOKEN" \
         https://speakr.example.com/api/v1/stats
    ```

=== "X-API-Token Header"
    ```bash
    curl -H "X-API-Token: YOUR_TOKEN" \
         https://speakr.example.com/api/v1/stats
    ```

A token is sent in a header. The `?token=` query parameter is deprecated and is off by default: every request that carries its token only in `?token=` gets `401` with the code `query_token_disabled`. A URL that contains a token can be recorded in proxy logs and browser history, so a header is the safer choice for every client.

An administrator can turn the query parameter on again with the `api_query_tokens_enabled` setting (`API_QUERY_TOKENS_ENABLED=true`) while older clients are changed. It is then accepted only on `GET` requests, and only with full-access tokens. A `POST`, `PUT`, `PATCH` or `DELETE` request that carries the token only in `?token=` gets `401` with the code `query_token_read_only`. Every response to a request that uses `?token=` carries the header `Deprecation: true`. The query parameter will be removed in a later release.

### Scopes

A token has full access or a set of scopes. Each endpoint below lists the scope it needs; `/api/v1/openapi.json` gives the same as `x-required-scopes` per operation.

| Scope | Allows |
|-------|--------|
| `read` | Every GET under `/api/v1` except webhook management: recordings, transcripts, summaries, notes, events, speakers, tags, folders, statistics, audio download |
| `write` | Editing recordings, notes and summaries; adding and removing tags; creating and editing tags, folders and speakers; assigning speakers |
| `upload` | `POST /recordings/upload` and the ASR Voice Recorder upload |
| `process` | Requests that use model or GPU time: transcribe, summarize, regenerate title, identify speakers, chat |
| `share` | Creating, listing and revoking shares |
| `delete` | Deleting recordings, audio, tags, folders and speakers |
| `webhooks` | Everything under `/api/v1/webhooks` |
| `account` | Account settings under `/api/v1/settings` |
| `voice` | [Identify Voices](#identify-voices): send voice embeddings and get the name of the matching speaker. Not part of full access. |

A token with no scopes is a full-access token and is reported as `["full"]`. Every token created before scopes existed is a full-access token. Full access covers every scope except `voice`: a token has the `voice` scope only when the scope list of the token names it. Scoped tokens work only in a header and only on API v1 routes. A scoped token without a needed scope gets `403` before anything changes:

```json
{
  "error": "This token does not have the 'write' scope",
  "code": "insufficient_scope",
  "required_scopes": ["write"],
  "token_scopes": ["read"]
}
```

with the header `WWW-Authenticate: Bearer error="insufficient_scope", scope="write"`.

### Current Token

```http
GET /api/v1/tokens/current
```

**Scope:** none (any valid token)

Returns the token used for the request. A request signed in through the web interface gets `404` with `"code": "not_found"`. For a token created through the [token exchange](#token-exchange), `sso_client_id` is the client ID of the app that exchanged, and `sso_client_name` is its display name when the administrator has set one in `sso_api_client_names`. Both are `null` for any other token. For a request made with an SSO access token, `id` is `null` and `sso_client_id` is the client the access token was issued to.

```json
{
  "id": 14,
  "name": "My app",
  "scopes": ["read", "write", "upload"],
  "created_at": "2026-10-02T09:00:00.000000Z",
  "expires_at": "2027-10-02T09:00:00.000000Z",
  "last_used_at": "2026-10-02T09:05:11.000000Z",
  "via": "header",
  "sso_client_id": null,
  "sso_client_name": null
}
```

### SSO Access Tokens

When the administrator turns on SSO access tokens (see [SSO Setup](../admin-guide/sso-setup.md#api-access-with-sso-access-tokens)), the `Authorization: Bearer` header may also carry the access token that an allowed app received from the same OIDC provider as Speakr. The request is then made as the Speakr user linked to the token's `sub`, with the scopes set in `sso_api_scopes` (default `read`), narrowed for the app by `sso_api_client_scopes` when the administrator lists it there. Only JWT access tokens are supported; an opaque access token gets `401`. An access token that fails any check gets the same `401` answer as an invalid API token. An SSO access token is not accepted in `?token=`.

For such a request, `GET /api/v1/tokens/current` returns `"id": null` and the client ID of the app in `sso_client_id`.

### Token Exchange

```http
POST /api/v1/tokens/exchange
```

**Scope:** none (any valid token passes the scope check, but only an SSO access token is accepted)

Creates a Speakr API token for the user of an SSO access token. An app that works in the background calls it once and then stores and uses the API token. The request must be authenticated with an SSO access token in the `Authorization` header. A request with a Speakr API token or a browser session gets `403` with `"code": "sso_token_required"`. The access token must also be issued to a client that the administrator lists in `sso_api_exchange_clients`; any other client gets `403` with `"code": "sso_exchange_not_allowed"`. This route is not listed in `/api/v1/openapi.json`, so a tool server built from that document never offers it.

| Field | Type | Description |
|-------|------|-------------|
| `name` | string | Required. Shown for the token in **Account settings** → **API tokens**. At most 100 characters. |
| `scopes` | array | Optional. A subset of the scopes allowed for the exchanging app: `sso_api_scopes`, narrowed by the app's entry in `sso_api_client_scopes` when it has one. Every allowed scope when omitted. |
| `expires_in_days` | integer | Optional. Days until the token expires; `0` or omitted means it does not expire. |

```bash
curl -X POST https://speakr.example.com/api/v1/tokens/exchange \
     -H "Authorization: Bearer SSO_ACCESS_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"name": "Mail sync", "scopes": ["read"], "expires_in_days": 365}'
```

The answer is `201` with the same fields as a token created in Account settings, including the plaintext token, which is shown only in this answer:

```json
{
  "id": 21,
  "name": "Mail sync",
  "token": "kQ3...",
  "scopes": ["read"],
  "created_at": "2026-11-12T10:00:00",
  "expires_at": "2027-11-12T10:00:00",
  "last_used_at": null,
  "revoked": false,
  "sso_client_id": "my-app"
}
```

A scope outside the scopes allowed for the app, a missing name or an invalid expiry gets `400`; the answer to a scope outside them lists the allowed scopes in `allowed_scopes`. An app whose entry in `sso_api_client_scopes` leaves no scope gets `400` with `"allowed_scopes": []`. The per-account token limit applies, so an account at the limit gets `409` with `"code": "token_limit_reached"`. The token appears in the user's token list with the note **Created through SSO by** and the app's client ID, and it is revoked there like any other token. `GET /api/v1/capabilities` reports `"sso_token_exchange": true` in `features` while the feature is on, and `"sso_exchange_provisioning"` whether accounts are created at the exchange.

When the access token is valid but no Speakr account has its subject, the exchange either creates the account, when the administrator turned on [account creation at the exchange](../admin-guide/sso-setup.md#accounts-that-do-not-exist-yet), or is refused with one of these codes. An invalid token still gets `401`.

| Status | `code` | What to do |
|--------|--------|------------|
| `403` | `sso_registration_closed` | No Speakr account is linked to the person. The person signs in to Speakr once with SSO. |
| `403` | `sso_exchange_not_allowed` | The client of the token may not exchange. |
| `403` | `sso_group_not_allowed` | The administrator limits SSO access to certain groups, and the token names none of them. See [Access and Administrators From Groups](../admin-guide/sso-setup.md#access-and-administrators-from-groups). |
| `409` | `sso_link_required` | A Speakr account with the email address of the person exists and is not linked to this identity. The person signs in to Speakr once with SSO, which links that account. |
| `403` | `sso_email_missing` | Account creation only: no email address was received from the provider. |
| `403` | `sso_email_not_verified` | Account creation only: the email address is not verified at the provider. |
| `403` | `sso_domain_not_allowed` | Account creation only: the domain of the email address is not allowed. |
| `403` | `sso_approval_pending` | The account waits for the approval of an administrator. Try again after the approval. |
| `502` | `sso_userinfo_failed` | Account creation only: the UserInfo endpoint of the provider did not answer, or answered for another subject. Try again later. |

Any other API call with such a token gets the usual `401`. While `REGISTRATION_REQUIRES_APPROVAL` is on, the answer is also `401` for the SSO access token of an account that is pending administrator approval; the exchange answers `403` with `sso_approval_pending`.

### SSO Status

```http
GET /api/v1/sso/status?client_id=CLIENT_ID
```

**Scope:** none (no authentication; a token sent here is ignored). Requests are limited per IP address.

The answer states whether the token exchange is available, for an app that holds no token yet. `client_id` is optional.

```json
{"sso_token_exchange": true, "sso_exchange_provisioning": false, "exchange_client_allowed": true}
```

| Field | Meaning |
|-------|---------|
| `sso_token_exchange` | SSO access tokens are on and at least one client may exchange. |
| `sso_exchange_provisioning` | An account is created at the exchange for a person without one, when the other conditions hold. |
| `exchange_client_allowed` | `null` without `client_id`. With it, `true` only when that client ID is in both `sso_api_allowed_clients` and `sso_api_exchange_clients`. |

No version and no other client IDs are returned.

### Revoke the Current Token

```http
DELETE /api/v1/tokens/current
```

**Scope:** none (any valid token, full or scoped)

Revokes the API token used for the request, and no other token. Afterwards the token gets `401`. A client that holds only a scoped token can revoke it this way, for example when its user signs out; `DELETE /api/tokens/<id>` accepts only a signed-in browser session. A request made with an SSO access token or a browser session has no API token to revoke and gets `400` with `"code": "no_api_token"`. `GET /api/v1/capabilities` reports `"token_self_revoke": true` in `features`.

```json
{"message": "Token revoked"}
```

### Capabilities

```http
GET /api/v1/capabilities
```

**Scope:** none (any valid token or a signed-in session)

Lists the features this instance supports. Read features here, not from the version string; a feature missing from `features` is not supported.

```json
{
  "speakr_version": "v0.10.11-alpha",
  "api_version": "1.1",
  "features": {"token_scopes": true, "changes_feed": true, "etags": true},
  "models_local": false
}
```

`models_local` is `true` only when the administrator sets `MODELS_ARE_LOCAL=true`, which states that the text, chat and embedding models all run on machines the administrator controls.

## OpenAPI Specification

| Endpoint | Description |
|----------|-------------|
| `GET /api/v1/docs` | Interactive Swagger UI |
| `GET /api/v1/openapi.json` | OpenAPI 3.0 specification |

Both addresses are available without signing in, by design. They describe the endpoints only and contain no user data or credentials.

Every operation in the specification has an `operationId`, which is required to add Speakr to Open WebUI as an OpenAPI tool server. When the specification is fetched with a scoped token, it lists only the operations that token may call, so a tool server built from it offers only those tools. A full token or a signed-in browser session receives every operation.

`POST /api/v1/tokens/exchange` is intentionally absent from the published specification. It is documented above for SSO clients that need to create an API token, and it should not be offered as a generic tool.

<div style="max-width: 90%; margin: 1.5em auto;">
  <img src="../../assets/images/screenshots/api-swagger-ui.png" alt="Swagger UI Documentation" style="border-radius: 8px; box-shadow: 0 4px 12px rgba(0,0,0,0.1);">
  <p style="text-align: center; margin-top: 0.5rem; font-style: italic; color: #666;">Interactive API documentation with Swagger UI at /api/v1/docs</p>
</div>

### Open WebUI

Speakr can be added to [Open WebUI](https://openwebui.com/) as an OpenAPI tool server. A model in an Open WebUI chat can then list and search your recordings and read their transcripts, summaries and notes.

1. In Speakr, create a token under **Account settings** → **API tokens** (see [API Tokens](api-tokens.md)). A **Read only** token covers searching and reading. Add the `process` scope only if the model may also chat with a recording or start a summary.
2. In Open WebUI, an administrator opens **Settings** → **Admin** → **Integrations** and adds a connection in the **Tools** section:
    - **Type:** OpenAPI
    - **URL:** `https://your-speakr-instance.com/api/v1`
    - **Auth:** Bearer, with the token from step 1
3. Save the connection. In a chat, turn on the Speakr tools from the **+** menu under **Tools**.

The specification is read from `/api/v1/openapi.json` under that URL, and each operation in it becomes one tool. With a scoped token, only the operations that token may call are listed, so nothing can be deleted or changed with a **Read only** token. Semantic search across recordings is available through the search operation (`mode=semantic`) when it is enabled on the server.

A connection added in the admin settings is called from the Open WebUI server, which must be able to reach the Speakr URL. A connection that a user adds under their own **Settings** → **Integrations** is called from that user's browser instead. Such calls require CORS headers, which are not part of Speakr's responses, so they are blocked unless Speakr and Open WebUI are served from the same origin or a reverse proxy in front of Speakr adds the headers.

Speech-to-text in Open WebUI is the job of a transcription server. If you use [WhisperX ASR Service](https://github.com/murtaza-nasir/whisperx-asr-service) with Speakr, you can use it for Open WebUI as well, as it has an OpenAI-compatible endpoint (`/v1/audio/transcriptions`). Audio transcribed this way is not stored in Speakr.

### Open WebUI with SSO

When Open WebUI and Speakr sign users in through the same OIDC provider, each Open WebUI user can reach their own Speakr recordings without a Speakr token.

1. The Speakr administrator turns on SSO access tokens with the Open WebUI client ID in `sso_api_allowed_clients` and not in `sso_api_exchange_clients` (see [SSO Setup](../admin-guide/sso-setup.md#api-access-with-sso-access-tokens)).
2. In Open WebUI, an administrator adds the connection as in the section above, with these values:
    - **Type:** OpenAPI
    - **URL:** `https://your-speakr-instance.com/api/v1`
    - **Auth:** System OAuth. No token is entered.
3. Each user signs in to Open WebUI through SSO. Each tool call is then made with that user's own access token, so only that user's recordings can be reached, with the scopes set in `sso_api_scopes`.

The provider must issue JWT access tokens; opaque access tokens are not supported. Each user must have signed in to Speakr with SSO at least once, so that the Speakr account is linked to the SSO identity. The specification is fetched without a user token, so the tool list contains every operation, and a call to an operation outside `sso_api_scopes` gets `403` with `"code": "insufficient_scope"`.

With Microsoft Entra ID, more steps are needed in Entra, in Open WebUI and in Speakr. See [Entra ID with Open WebUI](../admin-guide/sso-setup.md#entra-id-with-open-webui).

---

### MCP clients

For assistants that use the Model Context Protocol (MCP), such as Claude Code and Claude Desktop, a community MCP server is listed under [Unofficial Companion Apps](companion-apps.md#speakr-mcp).

## Stats

Dashboard-compatible statistics endpoint, designed for integration with homepage widgets like [gethomepage.dev](https://gethomepage.dev/).

### Get Statistics

```http
GET /api/v1/stats
```

**Scope:** `read`

**Query Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `scope` | string | `user` | `user` for personal stats, `all` for global (admin only) |

**Response:**

```json
{
  "recordings": {
    "total": 150,
    "completed": 120,
    "processing": 5,
    "pending": 20,
    "failed": 5
  },
  "storage": {
    "used_bytes": 5368709120,
    "used_human": "5.0 GB"
  },
  "queue": {
    "jobs_queued": 3,
    "jobs_processing": 1
  },
  "tokens": {
    "used_this_month": 450000,
    "budget": 1000000,
    "percentage": 45.0
  },
  "transcription": {
    "used_this_month_seconds": 3600,
    "used_this_month_minutes": 60,
    "budget_seconds": 36000,
    "budget_minutes": 600,
    "percentage": 10.0,
    "estimated_cost": 0.36
  },
  "activity": {
    "recordings_today": 3,
    "last_transcription": "2024-01-15T14:30:00Z"
  }
}
```

`recordings.pending` counts recordings that are `PENDING` or `QUEUED`, and `recordings.processing` counts recordings that are `STITCHING`, `PROCESSING` or `SUMMARIZING`.

??? example "gethomepage.dev Widget Configuration"
    ```yaml
    - Speakr:
        widget:
          type: customapi
          url: https://speakr.example.com/api/v1/stats
          headers:
            Authorization: Bearer YOUR_TOKEN
          mappings:
            - field: recordings.completed
              label: Completed
            - field: storage.used_human
              label: Storage
            - field: tokens.percentage
              label: Token Usage
              format: percent
            - field: transcription.percentage
              label: Transcription
              format: percent
            - field: activity.recordings_today
              label: Today
    ```

---

## Current User

### Get Current User

```http
GET /api/v1/users/me
```

**Scope:** `read`

Returns the authenticated user's profile, preferences, and group memberships. Useful for companion apps and automation flows that need to display the current user's identity.

**Response:**

```json
{
  "id": 42,
  "username": "alice",
  "email": "alice@example.com",
  "name": "Alice Johnson",
  "job_title": "Product Manager",
  "company": "Acme Inc",
  "is_admin": false,
  "email_verified": true,
  "sso_provider": null,
  "can_share_publicly": true,
  "can_create_groups": false,
  "preferences": {
    "ui_language": "en",
    "transcription_language": "en",
    "output_language": "en",
    "extract_events": true,
    "auto_speaker_labelling": true,
    "auto_speaker_labelling_threshold": 0.75,
    "auto_summarization": true,
    "show_timestamps_simple_view": false,
    "editor_autosave": true,
    "keyboard_shortcuts": true,
    "show_speaker_stats": true,
    "files_position": "below",
    "stats_position": "below",
    "auto_translation": false,
    "diarize": true
  },
  "group_memberships": [
    {
      "group_id": 3,
      "group_name": "Engineering",
      "role": "admin",
      "joined_at": "2024-01-10T08:00:00Z"
    }
  ],
  "storage": {
    "used_bytes": 244862976,
    "quota_bytes": 314572800,
    "available_bytes": 69709824
  }
}
```

`storage.quota_bytes` and `storage.available_bytes` are `null` when the user has no storage quota.

`can_create_groups` is `true` when the user may create groups: a site admin, or a user the administrator allows under **Who can create groups** (see [Group Management](../admin-guide/group-management.md#who-can-create-groups)). It is `false` while internal sharing is off. `GET /api/v1/capabilities` reports the same value as `features.can_create_groups`. API v1 has no group endpoints; groups are created and managed in the web interface.

---

## Recordings

### Upload Recording

```http
POST /api/v1/recordings/upload
```

**Scope:** `upload`

Upload a recording as multipart form-data and immediately queue transcription.

**Form Fields:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `file` | file | yes | Audio or video file |
| `title` | string | no | Title. Without it, the title comes from your title settings once the transcript exists. |
| `participants` | string | no | Comma-separated names, at most 500 characters |
| `meeting_date` | string | no | An ISO 8601 date or date-time from 1800 to 2100. Takes precedence over every other date source. A date-time without a zone is read as UTC; a date alone is stored as noon UTC. Another value gives `400` with the code `invalid_meeting_date`, and nothing is stored. |
| `file_last_modified` | string | no | The file's last-modified time in milliseconds since the epoch. Used when `meeting_date` is absent and no date is read from the file name. |
| `notes` | string | no | Notes |
| `folder_id` | integer | no | Folder (your own or a group folder you belong to) |
| `folder_name` | string | no | Folder by name, used without a `folder_id`; see below |
| `tag_ids[0]`, `tag_ids[1]`, ... | integer | no | Tags, in order (your own or group tags you belong to) |
| `tag_id` | integer | no | Single tag (legacy) |
| `tag_names[0]`, `tag_names[1]`, ... | string | no | Tags by name, after the tags given by id; see below |
| `external_refs` | string | no | JSON array of [external references](#external-references) without `id` |
| `idempotency_key` | string | no | 1 to 100 characters; see below |
| `strict` | boolean | no | `true`: a tag or folder in the request that you cannot use is an error (`400`). Default `false`: the tag or folder is left out and listed in `ignored`. |
| `allow_duplicate` | boolean | no | Used only while the System Setting `replay_duplicate_uploads` is on. `true`: the file is stored as a new recording although you already have a recording of the same bytes and kept span, and the response includes `duplicate_warning`. While the setting is off, every upload is stored and this field changes nothing. |
| `language` | string | no | Language hint (ISO 639-1) |
| `min_speakers`, `max_speakers` | integer | no | Speaker count limits |
| `hotwords`, `initial_prompt` | string | no | Transcription hints |
| `transcription_model` | string | no | One of the models the administrator allows |
| `prompt_variables` | string | no | JSON object of `{{name}}` values for the summary prompt |
| `keep_audio_only` | boolean | no | If `true`, the server discards the video stream and stores only the extracted audio. Lets you upload videos larger than `max_file_size_mb`, up to `max_audio_only_video_size_mb`, as long as the extracted audio fits the regular limit. When `VIDEO_RETENTION` is off at the server, this is implicit for video uploads. |
| `trim_start` | integer | no | Whole seconds. Keep from this second through the real end of the file. An empty string is the same as omitting the field. |
| `trim_end` | integer | no | Whole seconds. Keep from the start through this second. An empty string is the same as omitting the field. A value at or beyond the probed duration keeps through the real end. |

The meeting date is chosen in this order: `meeting_date`, a date in the file name (when you turned that on in your settings), `file_last_modified`, the date stored in the file, the upload time.

`trim_start` and `trim_end` are optional. Omit both, or send empty strings, and Speakr stores and transcribes the whole file. `trim_start` alone drops the head and keeps through the real end. `trim_end` alone drops the tail and keeps from the start. Together they keep that span. A range that still covers the whole file (start at 0, end omitted or at or beyond the duration) is stored with no cut. The upload is answered before the encode. The cut runs in the conversion that already happens before transcription, so the Transcript starts at the beginning of the kept audio and the Summary is of that Transcript. The size limit and the storage quota judge the file that was uploaded. After the kept media replaces it, the Recording's size and the Owner's quota follow the kept media.

**Tags by name.** With `tag_names[0]`, `tag_names[1]` and so on, a tag is given by its name. The `read` scope is not required. Only your own tags are found by name. A group tag is given by its id, or set as a default tag of the token. Upper and lower case are treated as equal when no tag has the exact spelling. A name without a matching tag, or with several, is listed in `ignored.tag_names`. Tags are never created by an upload.

**Folder by name.** With `folder_name`, the folder is given by its name. Only your own folders are found by name. A group folder is given by its id, or set as the default folder of the token. The name is matched in the same way as a tag name. A name without a matching folder, or with several, is returned in `ignored.folder_name`, and the default folder of the token is used if there is one. When the request also has a `folder_id`, `folder_name` is not used. Folders are never created by an upload.

**Default tags and folder of the token.** Tags and a folder can be set for a token (see [Tags and Folder for Uploads](api-tokens.md#tags-and-folder-for-uploads)). The default tags are added after the tags of the request. The default folder is used when the request has no `folder_id` and no `folder_name` with a matching folder.

**Idempotent uploads.** Send an `idempotency_key` (for example a message id and attachment number) when a client may retry. A repeat with the same key by the same user within 24 hours returns the recording the first call created, with `200` and `"idempotent_replay": true`; the file is not stored again and no second transcription is queued. Keys are per user.

**Duplicate uploads.** By default, an upload whose bytes and kept span match a recording you already own is stored again as a new recording, and the response includes `duplicate_warning` with the id, title and creation time of the earlier recording.

An administrator can turn on the System Setting `replay_duplicate_uploads` (`REPLAY_DUPLICATE_UPLOADS`, default `false`). With the setting on, such an upload is answered with the earlier recording: status `202`, `"duplicate_replay": true` and `"duplicate_of": <id>`. The file is not stored again and no second transcription is queued. `idempotent_replay` is not set in this answer: it keeps its one meaning, a match of the `idempotency_key`.

The match is made on the bytes as received and on the kept span (`trim_start`/`trim_end` after the file duration is resolved), among your own recordings only. The filename, notes, source and meeting date are not part of the match. When several earlier recordings match, the newest usable one is returned. A recording that is still queued or being processed is returned as it is.

The file is stored as a new recording, with `duplicate_warning`, in each of these cases:

- `allow_duplicate=true` was sent.
- The earlier recording failed, is archived, or its audio was removed or is missing.
- The upload names `language`, `min_speakers`, `max_speakers`, `hotwords`, `initial_prompt`, `transcription_model`, `prompt_variables` or `keep_audio_only` with a value other than the one the earlier recording was made with. A field that is left out matches any earlier value. Once the transcription job of the earlier recording has been removed from the job list, only `language`, `hotwords` and `initial_prompt` can still be compared, and any other named option stores a new recording.
- The kept span differs.

A replay returns the earlier recording unchanged. The `title`, `notes`, `meeting_date`, `participants`, `external_refs`, tags and folder of the second upload are not stored, and `ignored` names them: `{"tag_ids": [3], "folder_id": 7, "fields": ["title", "notes"]}`. The `idempotency_key` of a replayed upload is not stored either.

**Response:**

```json
// 202 Accepted
{
  "id": 123,
  "title": "Weekly sync",
  "status": "PENDING",
  "created_at": "2024-01-15T10:00:00Z",
  "meeting_date": "2024-01-15T09:00:00Z",
  "participants": "Dana, Omar",
  "file_size": 15728640,
  "original_filename": "meeting.mp3",
  "mime_type": "audio/mpeg",
  "notes": "Quick test upload",
  "external_refs": [{"id": 77, "system": "mailr", "kind": "event", "ref": "5f1c@example.com", "url": null, "label": null, "created_at": "2024-01-15T10:00:00.000000Z"}],
  "ignored": {"tag_ids": [], "tag_names": [], "folder_id": null, "folder_name": null}
}
```

`ignored` lists the tags and folder that were left out because you cannot use them. Default tags and the default folder of the token are listed by id.

An upload that would exceed the user's storage quota is refused with `507 Insufficient Storage`:

```json
{
  "error": "This upload would exceed your storage quota: 233.5 MB of 300.0 MB used, and the file is 80.0 MB.",
  "code": "storage_quota_exceeded",
  "used_bytes": 244862976,
  "quota_bytes": 314572800,
  "file_bytes": 83886080,
  "available_bytes": 69709824
}
```

`GET /api/v1/users/me` includes the same figures under `storage`, and `/api/v1/capabilities` lists `storage_quota`.

A file that cannot be ingested is refused with `400`. No recording is created and the file is not kept:

| Code | Meaning |
|------|---------|
| `empty_file` | The file part has no content. |
| `audio_decode_failed` | The file cannot be decoded as audio or video, for example a text file with an `.mp3` extension or a damaged file. Also a `trim_start` or `trim_end` sent when the duration cannot be read. |
| `invalid_trim_range` | A present trim field is not a whole number of seconds, the start is negative or past the end, or the span is empty (`trim_end` is not after `trim_start`). No Recording is created. |
| `trim_too_short` | The kept span is shorter than one second, the shortest a trim in the transcript editor keeps. No Recording is created. |

```json
{
  "error": "The uploaded file could not be read as audio. It may be corrupt or in an unsupported format.",
  "code": "audio_decode_failed"
}
```

A conversion that runs longer than `FFMPEG_TIMEOUT_SECONDS` is a server error: `500` with the code `audio_conversion_timeout`.

Unless `CONVERT_QUEUE_WORKERS` is `0`, most files are converted after the upload is answered. A file that ffprobe can read, with an audio track, is stored as it arrived, and a convert job converts it before the transcription is queued. If that conversion fails, the upload has already been accepted: the recording's status becomes `FAILED`, the error is shown in place of the transcript, and the `recording.transcription.failed` webhook is sent. The `400` and `500` answers above apply to files that ffprobe cannot read, to videos without an audio track, to videos over the regular size limit whose extracted audio has to fit it, and to parts of a join.

**Example:**

```bash
curl -X POST \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -F "file=@/path/to/audio.mp3" \
  -F "title=Weekly sync" \
  -F "participants=Dana, Omar" \
  -F 'external_refs=[{"system":"mailr","kind":"event","ref":"5f1c@example.com"}]' \
  -F "idempotency_key=msg-4411:part-2" \
  https://speakr.example.com/api/v1/recordings/upload
```

### ASR Voice Recorder Upload

```http
POST /api/v1/integrations/asr-voice-recorder/upload
```

**Scope:** `upload`

This adapter accepts the multipart webhook format sent by the Android **ASR Voice Recorder** app and queues the completed recording through Speakr's normal upload and transcription pipeline. Unlike other API endpoints, authentication comes from the required multipart `secret` field because the recorder cannot set a custom Authorization header.

**Form Fields:**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `file` | file | for uploads | Completed audio recording; omitted by ASR's connection test |
| `secret` | string | yes | A personal Speakr API token |
| `file_name` | string | no | Original filename override; sanitized by Speakr |
| `date` | integer | no | Recording time as Unix epoch seconds or milliseconds |
| `duration` | number | no | Accepted for compatibility but ignored; Speakr measures duration from the media |
| `note` | string | no | Stored as the recording's notes |

A session cookie or normal API Authorization header does not replace `secret` on this endpoint. Create a dedicated, expiring token with the `upload` scope for the recorder; a scoped token without `upload` is refused on this endpoint. The endpoint limits each source IP by both request count and total declared upload size; HTTP 429 means ASR should retry later. Multi-worker deployments using Flask-Limiter's in-memory storage should also enforce an aggregate upload rate at the reverse proxy.

When saving the webhook destination, ASR first sends an authenticated connection test without a file or recording metadata. Speakr returns HTTP 200 with `{"status":"ok","connection_test":true}` and does not create a recording. Completed deliveries still require the `file` field.

**Response:**

```json
// 200 OK
{
  "id": 123,
  "title": "Recording - interview.m4a",
  "status": "PENDING",
  "original_filename": "interview.m4a",
  "notes": "Interview recorded with an external microphone",
  "idempotent_replay": false
}
```

An empty or undecodable file is refused with `400` and the codes `empty_file` or `audio_decode_failed`, as on [Upload Recording](#upload-recording).

If ASR retries the same completed file with matching filename, note, and recording date for the same user, Speakr returns the existing recording with `idempotent_replay: true` instead of queueing another transcription. Identical audio submitted with different metadata remains a distinct recording. Simultaneous first deliveries are not a strict exactly-once guarantee.

**ASR Voice Recorder configuration:**

- Webhook URL: `https://speakr.example.com/api/v1/integrations/asr-voice-recorder/upload`
- Secret: the dedicated Speakr API token
- Method/body: ASR supplies the multipart POST automatically
- Expected success status: HTTP 200

A manual protocol check can be made with placeholder credentials:

```bash
curl -X POST \
  -F "secret=YOUR_DEDICATED_TOKEN" \
  -F "file=@recording.m4a" \
  -F "file_name=recording.m4a" \
  -F "note=Mobile recorder upload" \
  https://speakr.example.com/api/v1/integrations/asr-voice-recorder/upload
```

### List Recordings

```http
GET /api/v1/recordings
```

**Scope:** `read`

**Query Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `page` | integer | 1 | Page number |
| `per_page` | integer | 25 | Items per page (max: 100) |
| `status` | string | `all` | Filter: `all`, `pending` (`PENDING` or `QUEUED`), `processing` (`STITCHING`, `PROCESSING` or `SUMMARIZING`), `completed`, `failed` |
| `sort_by` | string | `created_at` | Sort field: `created_at`, `meeting_date`, `title`, `file_size`, `status`, `updated_at` |
| `sort_order` | string | `desc` | Sort order: `asc`, `desc` |
| `date_from` | string | - | Filter from date (ISO format, 1800 to 2100) |
| `date_to` | string | - | Filter to date (ISO format, 1800 to 2100); a date alone includes that whole day |
| `date_field` | string | `created_at` | What `date_from` and `date_to` filter: `created_at` or `meeting_date` |
| `updated_since` | string | - | Only recordings changed after this time (ISO 8601). Deletions are not listed; use the [changes feed](#changes-feed) for those. |
| `external_system`, `external_ref`, `external_kind` | string | - | Only recordings that carry this [external reference](#external-references) of yours (`external_kind` optional) |
| `scope` | string | `own` | `own`, `shared` (recordings other users shared with you) or `all` |
| `owner_id` | integer | - | Only recordings of this owner |
| `tag_id` | integer | - | Filter by tag ID. A tag you cannot see (a personal tag of another user on a recording shared with you, or a tag of a group you are not in) matches nothing. |
| `q` | string | - | Search query (title, participants) |
| `inbox` | boolean | - | Filter by inbox status |
| `starred` | boolean | - | Filter by starred status |
| `archived` | boolean | - | Filter by archive status. Omitted returns archived and unarchived recordings, as before. |
| `folder_id` | string | - | Filter by folder. Pass an integer folder ID to list recordings in that folder, or the literal `none` to list recordings not in any folder. A shared recording is listed only under the folder through which it was shared with you; the personal folder of its owner matches nothing, and `none` lists the recording. Requires folders to be enabled. |
| `include_children` | boolean | `false` | With `folder_id`, include recordings assigned to all descendant folders. |

A `date_from` or `date_to` that is not an ISO date or date-time from 1800 to 2100 (`9999-99-99`, `2026-02-30`) gives `400` with the code `invalid_parameter`, as a bad `updated_since` or `folder_id` does; it is not ignored.

The answer has a weak `ETag`; send it back in `If-None-Match` with the same query parameters, and an unchanged page answers `304 Not Modified` (see [Conditional Requests](#conditional-requests)).

**Response:**

```json
{
  "recordings": [
    {
      "id": 123,
      "title": "Team Meeting",
      "status": "COMPLETED",
      "created_at": "2024-01-15T10:00:00Z",
      "completed_at": "2024-01-15T10:05:00Z",
      "meeting_date": "2024-01-15T09:00:00Z",
      "file_size": 15728640,
      "original_filename": "meeting.mp3",
      "participants": "Alice, Bob",
      "is_inbox": false,
      "is_highlighted": true,
      "audio_available": true,
      "audio_duration": 1830.5,
      "has_transcription": true,
      "has_summary": true,
      "has_translation": false,
      "processing_time_seconds": 45.2,
      "transcription_duration_seconds": 38.1,
      "summarization_duration_seconds": 7.1,
      "folder_id": 5,
      "folder": {"id": 5, "name": "Client Calls"},
      "deletion_exempt": false,
      "error_message": null,
      "keep_audio_only": false,
      "tags": [
        {"id": 1, "name": "Work", "color": "#3B82F6"}
      ],
      "updated_at": "2024-01-15T10:05:00.000000Z"
    }
  ],
  "pagination": {
    "page": 1,
    "per_page": 25,
    "total": 150,
    "total_pages": 6,
    "has_next": true,
    "has_prev": false
  }
}
```

**Shared recordings.** With `scope=shared` or `scope=all` the list includes completed recordings other users shared with you (shared directly, through a group tag or through a group folder), as the web app's shared list does. Every item says whose it is:

```json
{
  "is_shared": true,
  "owner": {"id": 3, "username": "evan", "name": "Evan Ross"},
  "share": {"id": 51, "can_edit": false, "can_reshare": false, "source": "group_tag",
            "shared_at": "2026-09-20T10:00:00.000000Z"}
}
```

Your own recordings have `"is_shared": false, "owner": null, "share": null`. `owner.username` and `owner.name` are `null` unless the administrator sets `SHOW_USERNAMES_IN_UI=true`. For a shared recording, `is_inbox`, `is_highlighted` and `is_archived` are your own values and `tags` are the tags you can see. With internal sharing turned off, `shared` is empty and `all` is the same as `own`.

`updated_at` is the time of the last change a client can see: title, participants, notes, summary, transcript, status, dates, folder, flags, tags, events or sharing. It is present on every recording in API v1 and starts at `created_at`. `created_at`, `meeting_date` and `completed_at` are UTC, without a zone suffix.

### External References

A reference links a recording to an item in another system, such as a calendar event or a conversation in a mail client. References are private: you see only the ones you added, and a user a recording is shared with sees only their own. Every recording in the API carries your references in `external_refs`.

```json
{
  "id": 77,
  "system": "mailr",
  "kind": "event",
  "ref": "5f1c@example.com@2026-10-06T15:00:00Z",
  "url": "https://mail.example.com/calendar/event/5f1c",
  "label": "Weekly sync (6 Oct)",
  "created_at": "2026-10-06T16:02:11.000000Z"
}
```

`system` and `kind`: 1 to 40 characters of `a-z`, `0-9`, `_`, `.`, `-`. `ref`: 1 to 500 printable characters. `url`: optional, `http://` or `https://`, at most 1000 characters. `label`: optional, at most 200 characters. At most 50 references per user per recording (`409 conflict`).

```http
GET /api/v1/recordings/{id}/external-refs
```

**Scope:** `read`

```http
POST /api/v1/recordings/{id}/external-refs
```

**Scope:** `write`

Adds one reference: `201` with the new reference, or `200` with the existing one when you already added the same `system`, `kind` and `ref`.

```http
PUT /api/v1/recordings/{id}/external-refs?system=mailr
```

**Scope:** `write`

Replaces your references of that system with `{"external_refs": [...]}` and returns the new list. References of other systems stay.

```http
DELETE /api/v1/recordings/{id}/external-refs/{ref_id}
```

**Scope:** `write`

`204`. The writes need edit access to the recording, and a reference change counts as a recording change (`updated_at`, `fields_changed: ["external_refs"]`).

To find recordings by reference, filter the list: `GET /api/v1/recordings?external_system=mailr&external_ref=<ref>`, optionally with `&external_kind=event`.

### Changes Feed

```http
GET /api/v1/recordings/changes
```

**Scope:** `read`

Every create, edit and delete of your recordings since a cursor, each once and in its latest state. This is the way to keep a copy of your recordings in sync without listing the whole collection.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `cursor` | string | - | `next_cursor` from the previous answer. Without it, the answer lists every recording (a full pass) and no older deletions. |
| `limit` | integer | 100 | 1 to 500 |
| `scope` | string | `own` | `own`, `shared` or `all`. With `shared` or `all`, a share that is removed arrives as a delete with reason `access_revoked`. |

**Response:**

```json
{
  "changes": [
    {"type": "upsert", "recording": {"id": 412, "title": "Weekly sync", "updated_at": "2026-10-02T14:03:22.123456Z"}},
    {"type": "delete", "id": 398, "deleted_at": "2026-10-02T14:05:00.000000Z", "reason": "deleted"}
  ],
  "next_cursor": "eyJ1IjoiMjAyNi0xMC0wMlQxNDowNTowMC4wMDAwMDBaIiwiayI6MSwiaSI6Mzk4fQ",
  "has_more": false
}
```

- `recording` in an upsert has the same fields as one item of [List Recordings](#list-recordings).
- `reason` on a delete is `deleted` (by a user, the API or a merge), `retention` (auto-deletion) or `access_revoked` (a recording shared with you is no longer shared).
- Changes from the last two seconds wait for the next call, so a change saved late is never skipped.
- The cursor is opaque. Store `next_cursor` after every answer, including an answer with no changes.
- `400` with `"code": "invalid_parameter"`: the cursor cannot be read.
- `410` with `"code": "cursor_expired"`: the cursor is older than the deletions Speakr still keeps (`RECORDING_TOMBSTONE_DAYS`, default 90). Start again without a cursor.

A sync loop:

```text
cursor = stored cursor, or none
repeat:
    answer = GET /api/v1/recordings/changes?cursor=<cursor>
    if status is 410: drop the local copy's sync state, cursor = none, continue
    apply each change: upsert replaces the recording, delete removes it
    cursor = answer.next_cursor; store it
    if not answer.has_more: wait (or wait for a webhook), then repeat
```

### Conditional Requests

These requests send a weak `ETag` header:

| Request | Answer depends on |
|---------|-------------------|
| `GET /api/v1/recordings` | the recordings on the page, the total, every query parameter (page, per page, sort, filters) and the caller |
| `GET /api/v1/recordings/{id}` | the recording, its tags and folder, and the parameters |
| `GET /api/v1/recordings/{id}/transcript` | the transcript, the format and, for `format=text`, your transcript template |
| `GET /api/v1/recordings/{id}/summary` | the summary |
| `GET /api/v1/recordings/{id}/notes` | the notes you can see |
| `GET /api/v1/recordings/{id}/events` | the extracted events |
| `GET /api/v1/recordings/{id}/speakers` | the speakers and the voice suggestions |

Send the value back in `If-None-Match`. When nothing in the answer changed, the answer is `304 Not Modified` with no body. Treat the value as opaque. The access check comes first, so a caller without access gets `404`, never `304`; a list request with a missing token, a token without the `read` scope or a bad parameter gets its error, never `304`. The answers carry `Cache-Control: private, no-cache`.

```bash
curl -i -H "Authorization: Bearer $TOKEN" -H 'If-None-Match: W/"t412-1790950000000000-3f2a9c0d1b7e4a55"' \
     https://speakr.example.com/api/v1/recordings/412/transcript
```

### Get Recording Details

```http
GET /api/v1/recordings/{id}
```

**Scope:** `read`

**Query Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `format` | string | `full` | `full` or `minimal` (excludes large text fields) |
| `include` | string | `transcription,summary,notes` | Comma-separated fields to include: `transcription`, `summary`, `notes`, `translation` |

**Response:**

```json
{
  "id": 123,
  "title": "Team Meeting",
  "status": "COMPLETED",
  "participants": "Alice, Bob",
  "created_at": "2024-01-15T10:00:00Z",
  "meeting_date": "2024-01-15T09:00:00Z",
  "completed_at": "2024-01-15T10:05:00Z",
  "file_size": 15728640,
  "original_filename": "meeting.mp3",
  "mime_type": "audio/mpeg",
  "is_inbox": false,
  "is_highlighted": true,
  "audio_available": true,
  "audio_duration": 1830.5,
  "processing_time_seconds": 45.2,
  "transcription_duration_seconds": 38.1,
  "summarization_duration_seconds": 7.1,
  "translation_duration_seconds": null,
  "transcription_translation_language": null,
  "folder_id": 5,
  "folder": {"id": 5, "name": "Client Calls"},
  "deletion_exempt": false,
  "events": [
    {
      "id": 1,
      "title": "Follow-up Meeting",
      "start_datetime": "2024-01-22T10:00:00Z",
      "end_datetime": "2024-01-22T11:00:00Z",
      "description": "Discuss project progress",
      "location": "Conference Room A"
    }
  ],
  "error_message": null,
  "duplicate_info": null,
  "keep_audio_only": false,
  "transcription": "Alice: Hello everyone...",
  "summary": "## Meeting Summary\n- Key point 1...",
  "notes": "Personal notes..."
}
```

!!! note "Field notes"
    `audio_duration` is in seconds. The `*_duration_seconds` fields report how long each processing stage took. `events` is only populated when calendar-event extraction is enabled. `error_message` is non-null only when `status` is `FAILED`. `tags` lists the tags you can see. `duplicate_info` is `null` on a recording shared with you. `folder` / `folder_id` are populated when folders are enabled and the recording is assigned to one. `created_at`, `meeting_date` and `completed_at` are UTC, without a zone suffix.

!!! note "Transcript Formatting"
    The `transcription` field is automatically formatted using your default transcript template. Configure templates in Account Settings → Templates → Transcript formatting.

!!! note "Translation"
    `transcription_translation_language` is always returned and is `null` when the recording has no translation. The translation text is returned as `transcription_translation` only when `translation` is named in `include`, for example `?include=transcription,summary,notes,translation`. It is formatted with the same template as `transcription`, is `null` when the recording has no translation, and is omitted with `format=minimal`. In the list, `has_translation` reports whether a translation is stored. The segmented and subtitle forms of the translation are available from [Get Transcript](#get-transcript) with `translation=true`.

### Get Transcript

```http
GET /api/v1/recordings/{id}/transcript
```

**Scope:** `read`

**Query Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `format` | string | `json` | Output format: `json`, `text`, `srt`, `vtt` |
| `start`, `end` | number | - | JSON only: segments that overlap this window, in seconds |
| `max_segments` | integer | - | JSON only: at most this many segments; `next_start` gives the start time of the next one |
| `translation` | boolean | - | `true`, `1` or `yes`: the stored translation is the source instead of the transcript, in every format |
| `template_id` | integer | - | Text only: one of your transcript templates instead of your default template |

With `translation`, the response also has `"translation": true` and `translation_language`, the language of the translation. A recording without a translation returns `404` with the code `no_translation`. Without the parameter, the response has neither key.

A `template_id` that is not one of your templates returns `404` with the code `template_not_found`. The other formats ignore `template_id`.

=== "JSON Format"
    ```json
    {
      "format": "json",
      "kind": "segments",
      "duration": 1834.2,
      "segments": [
        {
          "index": 0,
          "speaker": "Alice",
          "speaker_label": "SPEAKER_00",
          "speaker_id": 12,
          "text": "Hello everyone",
          "sentence": "Hello everyone",
          "start_time": 0.0,
          "end_time": 2.5
        }
      ]
    }
    ```

    Every segment has every key above, whatever format the transcript was saved in; clients can rely on this shape. `text` and `sentence` are the same (`sentence` is kept for older clients). Times are seconds or `null`. `speaker_label` is the diarization label (also after the speaker was named), or `null` when it is not known. `speaker_id` is the id of the saved speaker the segment is linked to, else `null`; for a linked segment, `speaker` is that speaker's current name. A transcript without speaker segments returns `"kind": "plain"`, an empty `segments` list and the text in `raw`.

=== "Text Format"
    Uses your default transcript template, or the template in `template_id`, including its header:
    ```json
    {
      "format": "text",
      "content": "Alice: Hello everyone\n\nBob: Hi Alice..."
    }
    ```

=== "SRT Format"
    ```json
    {
      "format": "srt",
      "content": "1\n00:00:00,000 --> 00:00:02,500\nHello everyone\n\n2\n..."
    }
    ```

=== "VTT Format"
    ```json
    {
      "format": "vtt",
      "content": "WEBVTT\n\n00:00:00.000 --> 00:00:02.500\n<v Alice>Hello everyone\n\n..."
    }
    ```

Each segment is one cue in `srt` and `vtt`: blank lines in its text are left out, and a `-->` in the text is written as `->` in SRT and `--&gt;` in WebVTT.

### Get Summary

```http
GET /api/v1/recordings/{id}/summary
```

**Scope:** `read`

**Response:**

```json
{
  "summary": "## Meeting Summary\n\n### Key Points\n- Point 1...",
  "has_summary": true
}
```

### Get Notes

```http
GET /api/v1/recordings/{id}/notes
```

**Scope:** `read`

Notes are per user. The owner gets the recording's notes. A user the recording is shared with gets only their own personal notes, never the owner's; the same holds for `notes` in the recording details and in search.

**Response:**

```json
{
  "notes": "My personal notes about this meeting...",
  "has_notes": true
}
```

### Get Processing Status

```http
GET /api/v1/recordings/{id}/status
```

**Scope:** `read`

**Response:**

```json
{
  "id": 123,
  "status": "QUEUED",
  "queue_position": 2,
  "stage": "transcription",
  "processing_stage": "queued",
  "stage_detail": null,
  "progress": null,
  "progress_kind": null,
  "job_started_at": null,
  "cancel_requested": false,
  "error_message": null,
  "completed_at": null
}
```

**Status Values:**

| Status | Description |
|--------|-------------|
| `STITCHING` | The chunks of a live recording are being joined into one file |
| `PENDING` | Waiting in queue |
| `QUEUED` | Waiting for conversion or transcription (see `stage`) |
| `PROCESSING` | Transcription in progress |
| `SUMMARIZING` | Summary generation in progress. After an upload or a transcription reprocess the transcript is already stored and readable in this state; the summary job then sets `COMPLETED`. |
| `COMPLETED` | Processing finished successfully |
| `FAILED` | Processing failed (check `error_message`) |

When automatic summaries are on, a new transcript is stored before the summary is written: the recording is `SUMMARIZING` with its transcript, and `COMPLETED` once the summary job has ended. `recording.transcription.completed` and the completion email are sent at that point, so a client that reads the recording on `COMPLETED` or on that webhook finds the summary. A summary that fails leaves the recording `COMPLETED` with its transcript; the summary field holds the error, `recording.summary.failed` is sent, then `recording.transcription.completed`.

`stage` is the step the recording's waiting or running job belongs to: `conversion`, `transcription` or `summary`, or `null` when it has none. A recording stays `QUEUED` while its upload is converted and until its transcription starts; with `stage` set to `conversion`, a `queue_position` of `null` means the conversion is running.

`queue_position` is the recording's place among the waiting jobs of its queue, where `1` is the next job to start. Users take turns, so a recording can be ahead of files that were uploaded earlier by someone else. The value is `null` when none of the recording's jobs is waiting.

The remaining fields refer to the recording's waiting or running job and are `null` (`cancel_requested`: `false`) when it has none. A translation or an Inquire index job is not counted.

| Field | Meaning |
|-------|---------|
| `processing_stage` | `queued`, `converting`, `assembling`, `joining`, `transcribing`, `titling`, `summarizing` or `downloading` (`processing` for a job type with no mapped stage). The title of an upload is generated inside the transcription job, so `stage` is `transcription` while `processing_stage` is `titling`. The summary that follows runs as a job of its own on the summary queue, with `stage` `summary`. |
| `stage_detail` | The step reported by the transcription service: `waiting`, `preparing`, `transcribing`, `aligning` or `diarizing`; `null` when nothing is reported. |
| `progress` | `{"done": 3, "total": 8}` for a chunked transcription, `{"fraction": 0.42}` for a fraction measured by the transcription service, `null` when no measured number exists. No estimate is reported. |
| `progress_kind` | `chunks`, `fraction` or `null`. |
| `job_started_at` | Start of the running job in UTC with a trailing `Z`, for example `2026-11-15T09:30:05Z`; `null` while the job waits. |
| `cancel_requested` | `true` when a cancel of the running job was requested in the web interface and the job has not stopped yet. |

A job is canceled in the web interface. API v1 has no call for it. After the cancel of a first transcription, `status` is `FAILED` and `error_message` is `Processing was canceled.`; the transcription is started again with `POST /api/v1/recordings/{id}/transcribe`.

### Update Recording

```http
PATCH /api/v1/recordings/{id}
```

**Scope:** `write`

**Request Body:**

```json
{
  "title": "Updated Title",
  "participants": "Alice, Bob, Charlie",
  "notes": "Updated notes...",
  "summary": "Updated summary...",
  "meeting_date": "2024-01-15T09:00:00Z",
  "is_inbox": false,
  "is_highlighted": true,
  "is_archived": false,
  "folder_id": 5
}
```

All fields are optional. `title`, `participants`, `notes` and `summary` are strings or `null`. `participants` is at most 500 characters, `notes` and `summary` at most 200,000 each; a longer `title` is cut to 200. A value of another type, or a longer one, gives `400` with the code `invalid_parameter` and changes nothing. The same limits apply to Replace Notes and Replace Summary. Set `folder_id` to an integer to move the recording into that folder (you must have access to the target folder), or to `null` to remove it from any folder. Moving a recording into a folder requires folders to be enabled; `null` also works while they are off, and ends the shares the folder gave. Setting the folder that the recording is already in changes no share. A scoped token needs the `share` scope for a move that gives someone more access (`403 insufficient_scope`). On a recording shared with you, re-share permission is also required for a group folder (`403 recording_share_denied`), and you can take the recording out only of a folder of a group you administer, without a change of its protection from deletion (`403 recording_modify_denied`).

`meeting_date` is read as on [Upload Recording](#upload-recording): an ISO 8601 date or date-time from 1800 to 2100, a date-time without a zone as UTC, a date alone as noon UTC. `null`, `""` or blanks remove the date. Another value gives `400` with the code `invalid_meeting_date` and changes nothing.

On a recording shared with you, `is_inbox`, `is_highlighted`, `is_archived` and `notes` are your own values: setting them changes them for you only, and the owner's values stay as they are. The response and `GET /api/v1/recordings/{id}` show your values. `notes` on a recording shared with you are your personal notes, as with Replace Notes. These four fields need view access only, as in the web app; a request with any other field needs edit access (`403 permission_denied` otherwise, with nothing changed).

### Replace Notes

```http
PUT /api/v1/recordings/{id}/notes
```

**Scope:** `write`

The owner replaces the recording's notes. A user the recording is shared with, even with view access only, replaces their own personal notes; the owner's notes do not change. `notes` in `PATCH /api/v1/recordings/{id}` follows the same rule.

**Request Body:**

```json
{
  "notes": "New notes content..."
}
```

### Replace Summary

```http
PUT /api/v1/recordings/{id}/summary
```

**Scope:** `write`

**Request Body:**

```json
{
  "summary": "## New Summary\n- Point 1..."
}
```

### Regenerate Title

```http
POST /api/v1/recordings/{id}/regenerate_title
```

**Scope:** `process`

Regenerates the automatic title from the stored transcript, using the same
naming template and title step as processing. Requires edit access. When the
title needs an LLM call, the recording must have a usable transcript and a
text model must be configured.

**Response:**

```json
{
  "success": true,
  "title": "Weekly project review",
  "recording": {}
}
```

`400` means there is no usable transcript for a title, or that the recording
is processing or waiting to be processed (`recording_already_processing`),
`403` means the caller cannot edit the recording, `404` means the recording does not exist, `503`
means no text model is configured, and `500` means title generation failed.

### Delete Audio, Keep Transcript

```http
POST /api/v1/recordings/{id}/delete-audio
```

**Scope:** `delete`

Deletes the recording's media file (the video, for a recording with retained video) and keeps the transcript, summary, notes and attachments. Requires the same permission as deleting the recording. Returns `409` when the audio is already removed or the recording is still processing.

**Response:**

```json
{
  "success": true,
  "audio_deleted_at": "2026-09-29T06:50:17.968177"
}
```

### Delete Recording

```http
DELETE /api/v1/recordings/{id}
```

**Scope:** `delete`

**Response:**

```json
{
  "success": true,
  "message": "Recording deleted"
}
```

---

## Live Text

The draft text of a recording that is being made in the browser, when [live text](../admin-guide/system-settings.md#live-text) is enabled. You can read only your own recordings.

### List Running Recordings

```http
GET /api/v1/live-text
```

**Scope:** `read`

```json
{
  "live_texts": [
    {"id": "0b9c2f2e-6a0e-4c0b-8a53-0f6f1c1f2a77", "started_at": "2026-12-26T15:00:04.120000Z"}
  ]
}
```

A recording without speech for 10 minutes is not listed until the next speech.

### Read Live Text

```http
GET /api/v1/live-text/{id}?since=0
```

**Scope:** `read`

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `since` | integer | 0 | `next_since` from the previous answer. Only newer segments are returned. |

```json
{
  "id": "0b9c2f2e-6a0e-4c0b-8a53-0f6f1c1f2a77",
  "started_at": "2026-12-26T15:00:04.120000Z",
  "ended": false,
  "segments": [
    {"id": 81, "start_time": 12.4, "end_time": 16.9, "speaker": "SPEAKER_01", "text": "The printer contract ends in March."}
  ],
  "speakers": {"SPEAKER_01": "Dana"},
  "next_since": 81,
  "has_more": false
}
```

- `start_time` and `end_time` are seconds from the start of the recording. Pauses of the recording are not counted.
- `speaker` is a provisional label, or `null` when the voice is not known. `speakers` has the names of the labels that match a saved voice profile, for all segments of the recording.
- An answer has at most 1000 segments. When `has_more` is `true`, repeat the request with `next_since`.
- `ended` is `true` when the recording has stopped.
- `404` with `"code": "live_text_not_found"`: the recording was uploaded or discarded, or the text was deleted after a day. After an upload, read the [transcript](#get-transcript) of the recording.
- New text is available about every 8 to 16 seconds. A request every 10 seconds is sufficient.

## Share Links

### Create or Reuse a Share Link

```http
POST /api/v1/recordings/{id}/share
```

**Scope:** `share`

Only the recording's owner can create a link. Without `force_new`, the newest link of the recording is reused.

```json
{"share_summary": true, "share_notes": false, "share_attachments": false, "force_new": false, "update_existing": false, "expires_in_days": 30}
```

| Field | Default | Meaning |
|-------|---------|---------|
| `share_summary` | `true` | Show the summary on the shared page |
| `share_notes` | `false` | Show the owner's notes. Off unless asked (the web dialog defaults to on). |
| `share_attachments` | `false` | Allow downloads of current and future attachments through this link. |
| `force_new` | `false` | Create a new link even when one exists |
| `update_existing` | `false` | Give a reused link the flags of this request. Without it a reused link keeps its flags, and `flags_differ` says when they differ from the request. |
| `expires_in_days` | none | 1 to 3650; after that the link answers `404`. Applied only when a new link is created: a reused link keeps its existing expiration. |

`201` for a new link, `200` for a reused one:

```json
{
  "share_url": "https://speakr.example.com/share/AbC123",
  "existing": true,
  "flags_differ": false,
  "share": {"id": 31, "share_summary": true, "share_notes": false, "share_attachments": false,
            "created_at": "2026-10-02T09:00:00.000000Z", "expires_at": null, "active": true}
}
```

`active` is `false` while the link is answered with `404`: public sharing is turned off, your account no longer has the permission to share publicly, or the link has expired. The link is kept, and it is served again when the administrator turns public sharing on again or returns the permission. An expired link stays expired.

`expires_in_days` is read only on the path that creates a link. Without `force_new`, the answer is an existing link and its `expires_at` is unchanged, even when the request sent a different number of days. To get a link with a new expiration, send `force_new: true`; the earlier link keeps its own expiry and continues to work until it expires or is revoked.

`403` with `code` `feature_disabled` (public sharing is off), `not_permitted` (your account may not create public links) or `https_required` (the link would not be an HTTPS link: when `APP_BASE_URL` is set, its scheme decides and links use that address; otherwise the request must arrive over HTTPS, and behind a reverse proxy Speakr reads `X-Forwarded-Proto`, see `TRUSTED_PROXY_HOPS` and `TRUSTED_PROXIES`). Creation does not check that the instance is reachable from the internet; the link only opens from a network that can reach its address.

Requesting `share_attachments: true` while attachments or public attachment access are disabled returns `403` with `code` `public_attachments_disabled`. The returned flag describes the saved choice. Site settings can block downloads even when the flag is true.

### List Share Links

```http
GET /api/v1/recordings/{id}/shares
```

**Scope:** `share`

Your links of the recording, newest first, each with its `share_url` and its `active` state.

### Revoke a Share Link

```http
DELETE /api/v1/shares/{share_id}
```

**Scope:** `share`

`204`. The link stops working at once.

## Search

### Search Recordings

```http
GET /api/v1/search
```

**Scope:** `read`

Finds words in the titles, participants, notes, summaries and transcripts of your recordings, with the time and speaker of each transcript hit. Keyword search works on every installation; semantic search needs Ask Ambrose (`ENABLE_INQUIRE_MODE`).

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `q` | string | required | 2 to 500 characters. Words are matched separately; `"a quoted phrase"` stays together. Every word must appear in the recording. `%` and `_` are literal. |
| `mode` | string | `keyword` | `keyword`, `semantic`, or `auto` (semantic when available, else keyword) |
| `fields` | string | all | Comma list of `title`, `participants`, `notes`, `summary`, `transcript` (keyword mode) |
| `scope` | string | `own` | `own`, `shared` or `all` (see [List Recordings](#list-recordings)) |
| `recording_ids` | string | - | Comma list of recording ids |
| `tag_id`, `folder_id` | - | - | As on [List Recordings](#list-recordings), for the tags and folders you can see: your own tags and folders, and the tags and folders of your groups. On a recording shared with you, a personal tag or folder of its owner matches nothing. |
| `include_children` | boolean | `false` | With an integer `folder_id`, also search the recordings in all descendant folders, as on [List Recordings](#list-recordings). It has no effect without `folder_id` or with `folder_id=none`. |
| `speaker` | string | - | Transcript hits of this speaker only (exact name, any case). A diarization label such as `SPEAKER_00` is ignored, as if the parameter was not sent. |
| `date_from`, `date_to` | string | - | ISO dates or date-times; a date alone includes that whole day |
| `date_field` | string | `meeting_date` | `meeting_date` (the creation time where a recording has none) or `created_at` |
| `limit` | integer | 20 | 1 to 50 hits |
| `page` | integer | 1 | Keyword mode |

**Response:**

```json
{
  "query": "budget freeze",
  "mode_used": "keyword",
  "results": [
    {
      "recording_id": 412,
      "title": "Weekly sync",
      "meeting_date": "2026-09-29T15:00:00Z",
      "field": "transcript",
      "segment_index": 87,
      "start_time": 754.2,
      "end_time": 761.0,
      "speaker": "Dana",
      "text": "So the budget freeze applies to travel only.",
      "match_spans": [[7, 13], [14, 20]],
      "score": 0.7
    }
  ],
  "page": 1,
  "has_more": false
}
```

- Keyword hits: the title and participants as a whole, notes and summaries per line, transcripts per segment. `text` is at most 400 characters around the first match; `match_spans` are character offsets into `text`. A transcript without speaker segments gives hits with `start_time` and `segment_index` set to `null`.
- `score` is the share of the query words in the hit times a weight per field (title 1.0, summary 0.9, notes and participants 0.8, transcript 0.7). Ties go to the newer recording.
- Keyword mode reads at most the 200 newest matching recordings per request.
- Semantic hits come from the Inquire index: `field` is `transcript`, `segment_index` is `null`, `score` is the similarity. The query text is sent to the embedding model of the instance; `GET /api/v1/capabilities` reports `features.search.semantic` and `models_local`.
- `mode=semantic` on an instance without Ask Ambrose (`ENABLE_INQUIRE_MODE` off): `409` with `"code": "semantic_unavailable"`.
- When the embedding provider is unavailable during a semantic search, a keyword search is run instead. The response then has `"mode_used": "keyword"` and a `degraded_reason`, such as `embedding_api_unavailable`, and `score` is the share of the query words in the hit.
- Limit: 30 requests per minute per token (`API_SEARCH_RATE_LIMIT`).

## Tags

### List Tags

```http
GET /api/v1/tags
```

**Scope:** `read`

Returns both personal tags and group tags you have access to. `?name=` returns only the tag with that name (any case), so a client can find a tag by name. `auto_share_on_apply` and `share_with_group_lead` take effect on group tags only, as on [Update Tag](#update-tag).

**Response:**

```json
{
  "tags": [
    {
      "id": 1,
      "name": "Work Meetings",
      "color": "#3B82F6",
      "is_group_tag": false,
      "group_id": null,
      "custom_prompt": "Focus on action items...",
      "default_language": "en",
      "default_min_speakers": 2,
      "default_max_speakers": 10,
      "protect_from_deletion": false,
      "group_name": null,
      "auto_share_on_apply": true,
      "share_with_group_lead": true,
      "can_edit": true
    }
  ]
}
```

### Create Tag

```http
POST /api/v1/tags
```

**Scope:** `write`

**Request Body:**

```json
{
  "name": "Interviews",
  "color": "#10B981",
  "custom_prompt": "Extract candidate qualifications...",
  "default_language": "en",
  "default_min_speakers": 2,
  "default_max_speakers": 3,
  "group_id": null
}
```

### Update Tag

```http
PUT /api/v1/tags/{id}
```

**Scope:** `write`

**Request Body:**

```json
{
  "name": "Updated Name",
  "color": "#EF4444",
  "custom_prompt": "New prompt...",
  "group_id": 3,
  "auto_share_on_apply": true,
  "share_with_group_lead": true
}
```

All fields are optional. With `group_id`, the tag is moved to a group, or made personal again with `null`. Only the creator of a group tag can make the tag personal. To move a tag to a group, you must be an admin of that group, and the group tag must be allowed on each recording with the tag (on another user's recording, edit access and re-share permission are required). `auto_share_on_apply` and `share_with_group_lead` apply to group tags only. After a change of `group_id`, the completed recordings that carry the tag are shared as the new values say, as in the web app, and access the tag no longer gives ends. Turning on `auto_share_on_apply` or `share_with_group_lead` shares your own completed recordings with the tag, and recordings tagged from then on; a recording of another user is shared by the values that applied when the tag was added, until its owner adds the tag again. Turning one off ends access on every recording. Manual shares and access through another group tag or group folder stay. A change that creates shares, or that turns on `auto_share_on_apply` or `share_with_group_lead`, requires the `share` scope. A new or shorter `retention_days`, the removal of a period longer than the global one, and the end of `protect_from_deletion` require the `delete` scope, also when a tag is created. When a group tag becomes personal, it is removed from the recordings of other users; a recording that was protected by the tag, or kept for longer because of it, is then excluded from automatic deletion. The same holds for the recordings of other users when a tag is changed so that they would be deleted earlier, or deleted. Without the scope the answer is `403 insufficient_scope` and nothing is changed. The response contains the updated tag, including `group_id`, `is_group_tag`, `auto_share_on_apply` and `share_with_group_lead`.

### Delete Tag

```http
DELETE /api/v1/tags/{id}
```

**Scope:** `delete`

### Add Tags to Recording

```http
POST /api/v1/recordings/{id}/tags
```

**Scope:** `write`

**Request Body:**

```json
{
  "tag_ids": [1, 2, 3]
}
```

Adds the tags after the ones already on the recording, by the rules of the web app. Your own personal tag needs view access to the recording, so a recipient of a view-only share can add it. A group tag needs a member of the group who owns the recording or administers the group, with edit access. On another user's recording, re-share permission is also required for a group tag (`recording_share_denied`), unless the recording is already shared as widely through a tag or folder of the group. Another user's personal tag cannot be added. A tag you may not add is left out and reported in `errors`.

**Tags that share.** A group tag with *auto-share on apply* (or *share with group lead*) shares a completed recording with the group, as in the web app: admins get edit access, members read access; a recording still processing is shared when processing completes. A scoped token needs the `share` scope for such a tag, on this route, on `PUT`, on the batch update (`add_tag_ids`) and on an upload (`tag_ids`); without it the request gets `403 insufficient_scope` and nothing changes. The same holds when adding the tag would give someone back access that you had revoked or lowered. Adding a tag that the recording already has changes no share.

**Tags and retention.** The `delete` scope is needed when a recording would be deleted automatically at an earlier date than before: when a tag with a retention period is added, a tag that protects the recording is removed, or the recording is moved out of a folder that protects its recordings. This applies on this route, on `PUT` and `DELETE`, on [Update Recording](#update-recording) and on the batch update.

### Set Recording Tags

```http
PUT /api/v1/recordings/{id}/tags
```

**Scope:** `write`

Sets the recording's tags to exactly this list, in this order. A new tag follows the rules of Add Tags, and a tag left out follows the rules of Remove Tag. A tag you can see but may not remove stays on the recording, and so do the tags you cannot see (other users' personal tags and the tags of groups you are not in; the owner removes such a group tag with Remove Tag). A tag already on the recording can be listed to keep it. Without edit access, the tags already on the recording keep their order and new tags go after them. `tags` in the response lists the tags you can see after the change.

```json
{"tag_ids": [3, 9]}
```

**Response:**

```json
{
  "tags": [{"id": 3, "name": "Followed up", "color": "#10B981"}, {"id": 9, "name": "Client", "color": "#3B82F6"}],
  "added": [9],
  "removed": [4]
}
```

An unknown tag, or one you cannot use, gives `400` with `"code": "invalid_parameter"` and the refused ids in `tag_ids`; nothing changes.

### Remove Tag from Recording

```http
DELETE /api/v1/recordings/{id}/tags/{tag_id}
```

**Scope:** `write`

You remove your own personal tag with view access, and a group tag needs a member of the group who owns the recording or administers the group, with edit access. The owner of a recording may also remove any group tag from it, including a tag of a group the owner is not in. Only the owner removes a group tag that protects the recording from deletion or sets how long it is kept. Another user's personal tag stays. A refusal gives `403` with the reason in `code` (`personal_tag_remove_own_only`, `group_tag_remove_restricted`, `group_tag_remove_denied`, `tag_access_denied`); a tag that is not on the recording gives `404 tag_not_on_recording`. The shares a group tag gave end with it, unless another group tag or a group folder still gives them.

---

## Speakers

### List Speakers

```http
GET /api/v1/speakers
```

**Scope:** `read`

`?email=` returns the speaker with that address (any case).

A speaker is a person you named. A diarization label (`SPEAKER_00`, `Speaker 1`, `Speaker A`, `spk_0`, `Unknown`, `Unknown Speaker`) is never a speaker: it is absent from this list, it has no voice profile, and it is not part of `participants`. See [Diarization labels](#diarization-labels).

**Response:**

```json
{
  "speakers": [
    {
      "id": 1,
      "name": "John Doe",
      "use_count": 45,
      "last_used": "2024-01-15T14:30:00Z",
      "confidence_score": 0.87,
      "has_voice_profile": true,
      "email": "john@example.com",
      "aliases": ["Johnny"],
      "updated_at": "2024-01-15T14:30:00.000000Z"
    }
  ]
}
```

`email` and `aliases` are contact details you give your speakers. Only you see them: they are not part of shared recordings, public shares, exports or webhooks, and they are deleted with the speaker.

### Create Speaker

```http
POST /api/v1/speakers
```

**Scope:** `write`

**Request Body:**

```json
{
  "name": "Jane Smith",
  "email": "jane@example.com",
  "aliases": ["J. Smith"]
}
```

`email` and `aliases` are optional. A diarization label as `name`, or a `name` of more than 100 characters, gives `400` with the code `invalid_parameter`.

### Update Speaker

```http
PUT /api/v1/speakers/{id}
```

**Scope:** `write`

Changes the name, email or aliases; send only what changes. A new name appears in every recording the speaker is in (transcript, participants, search). `email` must be an address (stored in lower case); `null` or `""` removes it. `aliases`: at most 20 names of at most 100 characters, trimmed, duplicates (any case) dropped; `[]` removes them. A name another of your speakers has gives `409`. A diarization label as `name`, or a `name` of more than 100 characters, gives `400` with the code `invalid_parameter`.

**Request Body:**

```json
{
  "name": "Jane Doe",
  "email": "jane@example.com",
  "aliases": ["J. Doe"]
}
```

### Delete Speaker

```http
DELETE /api/v1/speakers/{id}
```

**Scope:** `delete`

### Merge Speakers

```http
POST /api/v1/speakers/merge
```

**Scope:** `delete`, `write`

```json
{
  "target_id": 5,
  "source_ids": [6, 7],
  "preview": false
}
```

The speakers in `source_ids` are merged into the speaker `target_id` and then deleted. Their voice samples and quotes are added to that speaker, and their name is replaced in your recordings. With `"preview": true`, the result is described and nothing is changed.

### Identify Voices

```http
POST /api/v1/speakers/identify
```

**Scope:** `voice`

For a client that computes voice embeddings itself, such as a desktop recorder with live diarization. The client sends up to 16 embeddings; for each one the answer names the saved speaker whose voice profile matches. The voice profiles stay on the server: no endpoint returns a voice embedding.

The endpoint is off by default. All of the following are required:

- The administrator has turned on the `enable_voice_identify` setting and has given the account the permission **Can identify voices through the API**. `GET /api/v1/capabilities` reports both together as `features.voice_identify`.
- The token names the `voice` scope. A full-access token does not include that scope, and an SSO access token never has it. A request with a browser session is refused. A token with the `voice` scope is created in **Account settings** > **API tokens** with **Custom** access; an existing token cannot be given the scope.

**Request body:**

```json
{
  "embeddings": {
    "a": [0.0132, -0.0871, 0.0458],
    "b": [0.0719, 0.0024, -0.0613]
  },
  "dimension": 256,
  "space_id": 1
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `embeddings` | object | yes | 1 to 16 embeddings. Each key is a name the client chooses, of 1 to 64 characters; each value is a list of 1 to 4096 finite numbers that are not all zero. All embeddings of a request have the same length. |
| `dimension` | integer | no | The dimension that the client expects the embedding space of the server to have. Another value gives `409`. |
| `space_id` | integer | no | The `space_id` of an earlier answer. `409` when the server uses another embedding space since then. |

The examples show three numbers per embedding; a real embedding has the dimension of the model.

**Response:**

```json
{
  "space_id": 1,
  "dimension": 256,
  "matches": {
    "a": {"speaker_id": 6, "name": "Jane Doe"},
    "b": null
  }
}
```

`matches` has one entry per submitted key: the best matching speaker of the token's owner, or `null` when no voice profile reaches the threshold of the speaker suggestions in the web interface. Only speakers of the account that owns the token are compared. The similarity is not returned.

Embeddings are comparable only when the client uses the embedding model of the transcription backend that Speakr uses. An embedding of another dimension, a `dimension` that differs from the dimension of the space, or a `space_id` other than the space in use gives `409` with the code `voice_space_mismatch`, and nothing is compared. Two models with the same dimension cannot be told apart by the server, so a client keeps the `space_id` of the first answer and sends it with later requests.

| Status | Code | Meaning |
|--------|------|---------|
| `400` | `voice_embeddings_required`, `voice_too_many_embeddings`, `voice_embedding_invalid`, `field_out_of_range` | The body is malformed, or has more than 16 embeddings |
| `403` | `insufficient_scope` | The token does not name the `voice` scope |
| `403` | `voice_token_required` | The request has a browser session and no token |
| `403` | `voice_identify_disabled`, `voice_identify_not_permitted` | The server setting is off, or the account does not have the permission |
| `409` | `voice_space_mismatch` | The embeddings do not belong to the embedding space in use |
| `429` | `token_rate_limit_exceeded`, `account_rate_limit_exceeded` | See [Rate Limits](#rate-limits) |

Submitted embeddings are not stored and not written to any log. Each request adds one row to the audit log with the id of the token and the number of embeddings. The time of the last use of each token is shown in **Account settings** > **API tokens**.

### Diarization labels

A diarization label is the placeholder of a voice that has not been named: `SPEAKER_00`, `SPEAKER_7`, `Speaker 1`, `Speaker A`, `spk_0`, `Unknown`, `Unknown Speaker`, in any case, and the default name of the segment editor in each interface language (`Sprecher 1`, `Orateur 1`). A single letter, a number alone and a name that only contains one of the words (`Speaker Johnson`, `Guest 1`) are names.

The fields of the API are unchanged. The following applies to the labels:

- **Transcripts.** A label is returned as before in `speaker` and `speaker_label` of a segment, with `speaker_id` `null`, and in [Get Recording Speakers](#get-recording-speakers) with `identified_name` `null`.
- **Speakers.** A label is never returned by [List Speakers](#list-speakers), and it is refused as a name by [Create Speaker](#create-speaker) and [Update Speaker](#update-speaker) with `400`.
- **Assigning names.** In `speaker_map` of `PUT /api/v1/recordings/{id}/speakers/assign`, a label given as the name is accepted: the segments are shown under that text, and no speaker, voice sample or quote is saved. When a named speaker of a recording is given a label again, the voice sample of that recording is removed from the profile of the person.
- **Participants.** Labels are removed from `participants` when it is written, by an upload, by [Update Recording](#update-recording) or by a change of the speakers. A value without a label is stored as sent.
- **Filters.** A label as a speaker filter is ignored, and the request succeeds as if the filter was not sent: `speaker` of [Search](#search), `filters.speakers` of [Inquire](#inquire), and `speaker:` in the `q` of the recording list of the web interface. Other values of the same filter are still applied.
- **Inquire passages.** In semantic search hits, `speaker` is `null` for a passage spoken mainly by an unnamed voice. The `text` of the passage still shows the label.

### Get Recording Speakers

```http
GET /api/v1/recordings/{id}/speakers
```

**Scope:** `read`

Returns the people in the recording with voice-based identification suggestions. Each entry is one person: the diarization `label`, the name given to it (`null` while unnamed), the saved speaker it is linked to, and `email` when you own both the recording and the speaker (`null` for anyone else).

**Response:**

```json
{
  "speakers": [
    {
      "label": "SPEAKER_00",
      "identified_name": "John Doe",
      "speaker_id": 1,
      "email": "john@example.com",
      "segment_count": 23
    }
  ],
  "suggestions": {
    "SPEAKER_01": [
      {"speaker_id": 2, "name": "Jane Smith", "similarity": 89.5}
    ]
  }
}
```

---

### Assign Speaker Names

```http
PUT /api/v1/recordings/{id}/speakers/assign
```

**Scope:** `write`

Assigns names to the diarization labels in a recording. Requires edit access.
Each value in `speaker_map` is either a name or an object with `name` and
`isMe`. A diarization label given as the name is accepted as text and does not
create a saved speaker or voice sample. Set `regenerate_summary` to queue a new
summary after the names change; a scoped token then needs `process` as well,
and without it gets `403` with nothing changed. On a recording that is processing or waiting
to be processed, the names are saved and the summary is queued when the
processing ends: `summary_queued` is `false` and `summary_deferred` says so
(`error` and the code `summary_follow_up_deferred`). A summary that starts
after the change reads the new names, so none is queued after it. Otherwise
`summary_deferred` is `null`.

**Request Body:**

```json
{
  "speaker_map": {
    "SPEAKER_00": "Jane Doe",
    "SPEAKER_01": {"name": "Bob", "isMe": false}
  },
  "regenerate_summary": false
}
```

**Response:**

```json
{
  "success": true,
  "message": "Speakers updated.",
  "recording": {"id": 123, "title": "Weekly sync", "participants": "Jane Doe, Bob", "status": "COMPLETED"},
  "summary_queued": false,
  "summary_deferred": null,
  "embeddings_updated": 2,
  "snippets_created": 2
}
```

`400` means `speaker_map` is missing or invalid, or that the transcription of
the recording has not finished (`transcript_not_ready_for_edit`: the recording
is waiting to be transcribed or is being transcribed, and the new transcript
would replace the names); `403` means edit access is required, and `404` means
the recording does not exist.

### Identify Speakers

```http
POST /api/v1/recordings/{id}/speakers/identify
```

**Scope:** `process`

Uses the chat model to suggest names from the transcript context. It returns
suggestions only and does not change the recording. The response contains a
`speaker_map` in the same shape accepted by [Assign Speaker Names](#assign-speaker-names).

View access to the recording is enough. A recording without a transcript or
with an unsupported transcript format answers `400`, and so does a recording
that is processing or waiting to be processed (`recording_already_processing`).
`503` means no text model is configured.

## Processing Operations

### Queue Transcription

```http
POST /api/v1/recordings/{id}/transcribe
```

**Scope:** `process`

**Request Body:**

```json
{
  "language": "en",
  "min_speakers": 1,
  "max_speakers": 5,
  "hotwords": "Speakr, WhisperX, diarization",
  "initial_prompt": "Technical discussion about audio transcription.",
  "transcription_model": "gpt-4o-transcribe-diarize"
}
```

All parameters are optional.

| Parameter | Type | Description |
|-----------|------|-------------|
| `language` | string | Language hint (ISO 639-1). Empty string forces auto-detect. |
| `min_speakers` | integer | Minimum speaker count for diarization. |
| `max_speakers` | integer | Maximum speaker count for diarization. |
| `hotwords` | string | Word-biasing hint. Connectors that accept biasing route this to their native parameter (WhisperX hotwords, Mistral context bias, OpenAI prompt). Connectors that ignore it drop it silently. |
| `initial_prompt` | string | Free-text context hint. Same per-connector behavior as `hotwords`. |
| `transcription_model` | string | Per-request model override. Validated against the admin-curated visible transcription models; falls back to the configured default if absent or invalid. Use [`GET /api/v1/transcription`](#transcription-connector) to discover valid values. |

**Response:**

```json
{
  "success": true,
  "job_id": "abc123",
  "status": "QUEUED",
  "message": "Transcription queued"
}
```

### Queue Summarization

```http
POST /api/v1/recordings/{id}/summarize
```

**Scope:** `process`

**Request Body:**

```json
{
  "custom_prompt": "Focus on technical decisions and action items only",
  "prompt_mode": "replace",
  "additional_instructions": "The client is Acme."
}
```

All fields are optional.

| Field | Description |
|-------|-------------|
| `custom_prompt` | A prompt for this run |
| `prompt_mode` | `replace` (default) runs `custom_prompt` instead of the recording's prompt; `append` adds it after that prompt |
| `additional_instructions` | Context for this run only, added after the prompt that runs |

Without `custom_prompt`, the recording's prompt is resolved as in the Regenerate summary dialog: tag prompts first, then the folder prompt, your default prompt, the admin default and the built-in default. On a recording shared with you, your own tags and default prompt are used, and the owner's folder prompt is not.

---

## Chat

### Chat with Recording

```http
POST /api/v1/recordings/{id}/chat
```

**Scope:** `process`

Ask questions about a recording's content using AI.

**Request Body:**

```json
{
  "message": "What were the main action items discussed?",
  "conversation_history": [
    {"role": "user", "content": "Who attended?"},
    {"role": "assistant", "content": "John and Jane attended..."}
  ]
}
```

`message` is at most 10,000 characters. A longer one answers `400` with `{"code": "invalid_parameter"}` and no model call is made. The same limit applies to the question in the web app's recording chat and on the Ask page.

`conversation_history` is optional: a list of objects, each with a `role` of `user` or `assistant` and a string `content`, oldest first. Any other shape answers `400` with `{"code": "invalid_parameter"}`. Send the whole conversation with each question; the model gets its newest 40 messages, and fewer when their `content` is longer than 60,000 characters together. Older messages are left out without an error, and an answer left first by that cut is left out too, so the kept history starts with a question.

**Response:**

```json
{
  "response": "The main action items were:\n1. Complete the report by Friday\n2. Schedule follow-up meeting...",
  "sources": []
}
```

**Sources.** With `"with_sources": true`, the transcript goes to the model with segment markers and the answer cites segments with short quotes. Citations in `response` become `[1]`, `[2]`, and `sources` lists them:

```json
{
  "response": "The freeze covers travel only [1].",
  "sources": [{"n": 1, "segment_index": 12, "start_time": 754.2, "end_time": 761.0,
               "speaker": "Dana", "quote": "the budget freeze applies to travel only", "verified": true}]
}
```

`verified` is `true` when the quote appears in that segment (ignoring case and spacing). A citation of a segment that does not exist has `segment_index: null` and `verified: false`.

**Token budget.** The tokens of each answer count toward the monthly token budget of the user. When the budget is used up, the response is `403` with `"code": "token_budget_exceeded"` and `"budget_exceeded": true`, and no model call is made.

`response` is the model's Markdown and may contain raw HTML. Show it as plain text, or sanitize the HTML you render from it, as described in "Rendering the answer" under [Ask Across Recordings](#ask-across-recordings).

The notes in the chat context are the ones you can see: your own for your recordings, your personal notes for a recording shared with you. Chat sends the transcript to the chat model of the instance; `GET /api/v1/capabilities` reports `models_local`.

---

## Inquire

### Ask Across Recordings

```http
POST /api/v1/inquire
```

**Scope:** `process`

Answers a question from the recordings you can read, with the search behind Ask Ambrose (and its agent when the administrator turned it on). Needs `ENABLE_INQUIRE_MODE` on the instance (`403 feature_disabled` otherwise).

```json
{
  "question": "What did we decide about the course redesign?",
  "filters": {"recording_ids": [412, 398], "tag_ids": [], "folder_ids": [], "speakers": [], "date_from": "2026-09-01", "date_to": null},
  "scope": "own",
  "mode": "auto",
  "stream": false,
  "history": []
}
```

- `question`: at most 10,000 characters after leading and trailing spaces are removed. A longer one answers `400` with `{"code": "invalid_parameter"}` and no model call is made.
- `history`: the earlier messages of the conversation, in the form and with the limits of `conversation_history` in [Chat with Recording](#chat-with-recording).
- `filters`: `tag_ids` and `folder_ids` name tags and folders you can see (your own, and those of your groups). An id of a tag or folder you cannot see, such as a personal tag of the owner of a recording shared with you, matches nothing.
- `mode`: `rag`, `agent` (`403 feature_disabled` when the agent is off) or `auto` (the agent when it is on).
- `scope`: `own`, `shared` or `all`, as on [List Recordings](#list-recordings).
- `stream: true` returns the server-sent events of the web app's Inquire (`delta`, `status`, `agent_step`, `agent_summary`, `error`, and `search_mode` when the search ran as a keyword search).

**Response** (`stream: false`):

```json
{
  "answer": "The redesign moves the project to week 6 [1] and drops the midterm [2].",
  "citations": [
    {"n": 1, "recording_id": 412, "title": "Weekly sync", "start_time": 754, "quote": null,
     "url": "/recordings/412?t=754"},
    {"n": 2, "recording_id": 398, "title": "Budget review", "start_time": null, "quote": null,
     "url": "/recordings/398"}
  ],
  "mode_used": "agent",
  "steps": 4,
  "usage": null
}
```

Every citation names a recording you can read. The question and the matching transcript passages go to the instance's chat model.

When the embedding provider is unavailable, the search is a keyword search. The response then has `"search_mode": "keyword"` and a `degraded_reason`, such as `embedding_api_unavailable`; with `stream: true`, one event carries the same two fields. Both fields are absent after a semantic search.

**Rendering the answer.** `answer`, and the `delta` events of `stream: true`, are the model's text as it wrote it: Markdown, which may contain raw HTML. The HTML can come from the question, from a transcript or from the model itself, for example `<img src=x onerror=...>`. Speakr does not escape or sanitize this text, because escaping would break the Markdown and the examples in code blocks. Treat it as untrusted input:

- Show it as plain text (for example with `textContent`), or
- Convert the Markdown to HTML and sanitize that HTML before it goes into a page. Never insert `delta` or `answer` into `innerHTML` without sanitizing it.

The web app takes the second route. It parses the whole answer so far with marked after each `delta`, sanitizes the result with DOMPurify (`static/js/markdown-safe.js`), and shows the text escaped when DOMPurify is not loaded. `thinking` is model text as well, and the web app shows it as plain text only. The other strings in the stream (`status` messages, step labels and details, `agent_summary`, `error`) can contain recording titles and speaker names; show them as plain text too.

The same holds for `response` from [Chat with Recording](#chat-with-recording) and for its stream in the web app.

---

## Events

### Get Calendar Events

```http
GET /api/v1/recordings/{id}/events
```

**Scope:** `read`

Returns calendar events extracted from the recording. The `events` in [Get Recording Details](#get-recording-details) are the same objects.

**Response:**

```json
{
  "events": [
    {
      "id": 1,
      "recording_id": 412,
      "title": "Follow-up Meeting",
      "start_datetime": "2024-01-22T10:00:00",
      "end_datetime": "2024-01-22T11:00:00",
      "floating": true,
      "description": "Discuss project progress",
      "location": "Conference Room A",
      "attendees": [
        {"name": "Dana Lee", "email": null},
        {"name": "Priya Shah", "email": "priya@example.org"}
      ],
      "reminder_minutes": 15,
      "created_at": "2024-01-15T10:05:00"
    }
  ]
}
```

- `floating: true`: `start_datetime` and `end_datetime` are wall-clock times as said in the recording, without a time zone. Show them as they are, in the user's own zone.
- `attendees` are objects: a name, an address, or both. A name the transcript gave without an address has `email: null`.
- Before v0.10.11-alpha, `attendees` in the recording details were plain strings.

### Download Events as ICS

```http
GET /api/v1/recordings/{id}/events/ics
```

**Scope:** `read`

Returns an ICS file containing all events from the recording. Times are floating (no zone). Attendees with an address are `ATTENDEE` entries; names without an address are listed at the end of the description. `reminder_minutes` becomes an alarm.

---

## Audio

### Download Audio

```http
GET /api/v1/recordings/{id}/audio
```

**Scope:** `read`

**Query Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `download` | boolean | `false` | `true` to force download, `false` to stream |

---

## Batch Operations

### Batch Update Recordings

```http
PATCH /api/v1/recordings/batch
```

**Scope:** `write`

**Request Body:**

```json
{
  "recording_ids": [1, 2, 3],
  "updates": {
    "is_inbox": false,
    "is_highlighted": true,
    "add_tag_ids": [5],
    "remove_tag_ids": [2],
    "folder_id": 5
  }
}
```

Supported `updates` fields: `is_inbox`, `is_highlighted`, `is_archived`, `add_tag_ids` (the same rules as adding tags to one recording, including the shares a group tag makes), `remove_tag_ids` (the same rules as removing a tag from one recording), and `folder_id` (move all selected recordings into that folder, or `null` to remove them from their folders; you must have access to the target folder, and moving into a folder requires folders to be enabled; `null` also works while they are off). A `403` is returned if you lack access to the target folder, and `404` if it does not exist. On a recording shared with you, `is_inbox`, `is_highlighted` and `is_archived` set your own values, as in the single update. These three fields, and tags added and removed by the tag rules, need view access to each recording; any other update needs edit access, as in the single update. `notes` is refused with `400 notes_not_batchable` before any change: notes belong to one recording, so they are set with the single update or Replace Notes.

**Response:**

```json
{
  "success": true,
  "updated": 3,
  "failed": 0,
  "results": [
    {"id": 1, "success": true},
    {"id": 2, "success": true},
    {"id": 3, "success": true}
  ]
}
```

### Batch Delete Recordings

```http
DELETE /api/v1/recordings/batch
```

**Scope:** `delete`

**Request Body:**

```json
{
  "recording_ids": [1, 2, 3]
}
```

### Batch Queue Transcriptions

```http
POST /api/v1/recordings/batch/transcribe
```

**Scope:** `process`

**Request Body:**

```json
{
  "recording_ids": [1, 2, 3]
}
```

At most 50 recordings per request; a longer list gets `400 bulk_reprocess_limit` and nothing is queued. Each recording follows the rule of a single transcribe: edit access is required, and a recording that is processing or waiting to be processed is refused. A refused recording is listed in `results` with `success: false`, its `error` and its `code` (`not_found`, `permission_denied` or `recording_already_processing`). A recording that cannot be queued has its code as well, for example `reprocess_audio_not_found`.

---

## Folders

Folders organize recordings into a one-to-many structure (a recording belongs to at most one folder).

!!! note "Folders must be enabled"
    The folders feature is off by default. An administrator must enable it under **System Settings → `enable_folders`**. While disabled, `GET /api/v1/folders` returns an empty list and the create/update/delete endpoints return `403 {"error": "Folders feature is not enabled"}`. A recording keeps its folder while folders are disabled, but the folder's settings (summary prompt, title instructions, naming and export templates, transcription defaults) do not apply to it; they apply again when folders are enabled. Recordings can still be taken out of their folders.

Folders can be personal or group-scoped. Personal folders are editable only by their owner. Group folders are visible to all members of the group but editable only by group admins. Each folder's `to_dict()` includes a `can_edit` flag indicating whether the calling user may modify it.

### List Folders

```http
GET /api/v1/folders
```

**Scope:** `read`

Returns personal folders plus any group folders you have access to.

**Response:**

```json
[
  {
    "id": 5,
    "name": "Client Calls",
    "color": "#10B981",
    "group_id": null,
    "parent_id": null,
    "is_group_folder": false,
    "group_name": null,
    "custom_prompt": "Focus on action items...",
    "default_language": "en",
    "default_min_speakers": 2,
    "default_max_speakers": 5,
    "default_hotwords": null,
    "default_initial_prompt": null,
    "default_transcription_model": null,
    "protect_from_deletion": false,
    "retention_days": null,
    "auto_share_on_apply": true,
    "share_with_group_lead": true,
    "naming_template_id": null,
    "naming_template_name": null,
    "export_template_id": null,
    "export_template_name": null,
    "created_at": "2024-01-10T08:00:00Z",
    "recording_count": 12,
    "total_recording_count": 18,
    "can_edit": true,
    "user_role": null
  }
]
```

### Get Folder

```http
GET /api/v1/folders/{id}
```

**Scope:** `read`

Returns a single folder. You must own a personal folder, or be a member of the group for a group folder. The response is the folder object above (with `can_edit`).

### Create Folder

```http
POST /api/v1/folders
```

**Scope:** `write`

**Request Body:**

```json
{
  "name": "Client Calls",
  "color": "#10B981",
  "group_id": null,
  "parent_id": null,
  "custom_prompt": "Focus on action items...",
  "default_language": "en",
  "default_min_speakers": 2,
  "default_max_speakers": 5,
  "default_hotwords": "Acme, Speakr",
  "default_initial_prompt": "Sales call.",
  "default_transcription_model": "gpt-4o-transcribe-diarize",
  "retention_days": null
}
```

Only `name` is required. Set `group_id` to create a group folder (you must be an admin of that group). Set `parent_id` to create a child folder; the parent must belong to the same user or group. Use `retention_days: -1` to mark the folder as protected from auto-deletion: its recordings are never deleted by retention, also while folders are turned off. Any other `retention_days` value is stored but not applied yet; auto-deletion uses the global period and tag periods only. Returns the created folder with `201`.

### Update Folder

```http
PATCH /api/v1/folders/{id}
PUT   /api/v1/folders/{id}
```

**Scope:** `write`

Accepts the same fields as create, plus `auto_share_on_apply` and `share_with_group_lead` for a group folder; all are optional. A folder cannot be moved beneath itself or a descendant, and a folder with child folders cannot change its group. Only the folder owner (personal) or a group admin (group folder) may update. With `group_id`, the folder is moved to a group, or made personal again with `null`. Only the creator of a group folder can make the folder personal. To move a folder to a group, you must be an admin of that group, with edit access and re-share permission on every recording in the folder that is owned by another user. After a change of `group_id`, the recordings in the folder are shared as the new values say, and access the folder no longer gives ends. Turning on `auto_share_on_apply` or `share_with_group_lead` shares your own recordings in the folder, and recordings put in it from then on; a recording of another user is shared by the values that applied when it was put in the folder. Turning one off ends access on every recording; manual shares and access through a group tag stay. When a group folder becomes personal, the recordings of other users leave it; one that the folder protected is then excluded from automatic deletion. A change that creates shares, or that turns on one of these two settings, requires the `share` scope, and the end of `protect_from_deletion` requires the `delete` scope. Returns the updated folder.

### Delete Folder

```http
DELETE /api/v1/folders/{id}
```

**Scope:** `delete`

Recordings in the deleted folder are unassigned (their `folder_id` becomes `null`); they are not deleted. Child folders are promoted to the deleted folder's parent, and their own descendants remain in place. Only the folder owner (personal) or a group admin (group folder) may delete.

**Response:**

```json
{"success": true}
```

!!! tip "Assigning recordings to folders"
    To move a recording into or out of a folder, set `folder_id` on [`PATCH /api/v1/recordings/{id}`](#update-recording) or in the `updates` object of [batch update](#batch-update-recordings). To list a folder's recordings, use `GET /api/v1/recordings?folder_id={id}` (or `folder_id=none` for unfiled recordings). Add `include_children=true` to include all descendant folders.

---

## Transcription Connector

### Discover Active Connector {: #transcription-connector }

```http
GET /api/v1/transcription
```

**Scope:** `read`

Returns the active transcription connector, the optional fields it accepts, the admin-curated list of selectable models, and the configured default model. Use this to drive client UIs and to know which values are valid for the `transcription_model` override on `/recordings/{id}/transcribe` and `/recordings/upload`.

**Response:**

```json
{
  "connector": "openai_transcribe",
  "capabilities": {
    "diarization": true,
    "speaker_count_control": false,
    "hotwords": true,
    "initial_prompt": true,
    "timestamps": true,
    "language_detection": true,
    "chunking": false
  },
  "models": [
    {"value": "gpt-4o-transcribe-diarize", "label": "GPT-4o Diarize"}
  ],
  "default_model": "gpt-4o-transcribe-diarize"
}
```

`connector` may be `null` when the legacy transcription architecture is in use. The `capabilities` flags indicate which optional request fields (`hotwords`, `initial_prompt`, speaker-count controls) the active connector honors; connectors that do not support a field drop it silently.

---

## User Settings

### Toggle Auto-Summarization

```http
PUT /api/v1/settings/auto-summarization
```

**Scope:** `account`

Enables or disables automatic summarization for the current user. The body
requires a boolean `enabled` value.

**Request Body:**

```json
{"enabled": false}
```

**Response:**

```json
{"success": true, "auto_summarization": false}
```

A missing `enabled`, or a value that is not a boolean flag, answers `400`.

## Webhooks

Webhooks deliver event notifications to an external URL when things happen to your recordings. Each webhook is owned by the user who creates it. The number of webhooks per user is capped (default 10, configurable by the administrator via `WEBHOOK_MAX_PER_USER`).

!!! info "Delivery security and reliability"
    Each delivery is signed twice with the webhook's secret: `Speakr-Signature-V2` (`t=<send time>,v1=<hex>`, HMAC-SHA256 of `"<t>." + raw body`; verify this one when present) and `Speakr-Signature` (`sha256=<hex>` of the raw body). Deliveries also carry `Speakr-Delivery-Id` (a UUID for idempotency; answer `2xx` to a repeat), `Speakr-Event`, `Speakr-Attempt`, and `Speakr-Timestamp` (not signed). `recording.updated` fires for every visible change, from the web app or the API. Failed deliveries are retried automatically; after a configurable number of consecutive failures (`WEBHOOK_AUTOPAUSE_FAILURES`, default 10) the webhook is auto-paused (`auto_paused: true`, `enabled: false`). Re-enabling it manually clears the auto-pause flag.

For administrator-level configuration and receiver setup, see the [Webhooks admin guide](../admin-guide/webhooks.md).

### Event Types

These are the event types a webhook can subscribe to:

| Event | Fired when |
|-------|-----------|
| `recording.created` | A recording is created |
| `recording.transcription.started` | Transcription begins |
| `recording.transcription.completed` | Transcription finishes successfully |
| `recording.transcription.failed` | Transcription fails |
| `recording.summary.completed` | Summary generation finishes |
| `recording.summary.failed` | Summary generation fails |
| `recording.events.extracted` | Calendar events are extracted |
| `recording.updated` | A recording is updated |
| `recording.deleted` | A recording is deleted |
| `recording.share.created` | A public share link is created |
| `recording.share.revoked` | A public share link is revoked |
| `meeting_bot.started` | A meeting bot is sent to a meeting |
| `meeting_bot.recording` | A meeting bot starts recording |
| `meeting_bot.ended` | A meeting bot leaves its meeting |
| `meeting_bot.failed` | A meeting bot ends without a recording |
| `webhook.test` | A manual test delivery (see Test Webhook below) |

The `data` of most recording events holds the `title` of the recording, and `recording.created` also holds `original_filename`. An administrator can leave both fields out of every payload (`webhook_omit_titles`); a receiver then identifies the recording by `recording_id`. Delivery records are removed after `webhook_delivery_retention_days` (default 30 days), so an older delivery is no longer listed and cannot be replayed.

### List Webhooks

```http
GET /api/v1/webhooks
```

**Scope:** `webhooks`

**Response:**

```json
{
  "webhooks": [
    {
      "id": 1,
      "user_id": 42,
      "name": "n8n pipeline",
      "url": "https://hooks.example.com/speakr",
      "allow_http": false,
      "events": ["recording.transcription.completed", "recording.summary.completed"],
      "enabled": true,
      "auto_paused": false,
      "consecutive_failures": 0,
      "created_at": "2024-01-15T10:00:00Z",
      "updated_at": "2024-01-15T10:00:00Z",
      "last_delivery_at": "2024-01-16T09:30:00Z"
    }
  ],
  "event_types": [
    "recording.created",
    "recording.transcription.started",
    "recording.transcription.completed",
    "recording.transcription.failed",
    "recording.summary.completed",
    "recording.summary.failed",
    "recording.events.extracted",
    "recording.updated",
    "recording.deleted",
    "recording.share.created",
    "recording.share.revoked",
    "meeting_bot.started",
    "meeting_bot.recording",
    "meeting_bot.ended",
    "meeting_bot.failed",
    "webhook.test"
  ],
  "max_per_user": 10
}
```

The webhook's HMAC `secret` is **never** returned by this endpoint. It is shown only once, in the create and rotate-secret responses.

### Create Webhook

```http
POST /api/v1/webhooks
```

**Scope:** `webhooks`

**Request Body:**

```json
{
  "name": "n8n pipeline",
  "url": "https://hooks.example.com/speakr",
  "events": ["recording.transcription.completed"],
  "allow_http": false,
  "enabled": true
}
```

`name`, `url`, and a non-empty `events` array are required; every event must be a known event type. `allow_http` (default `false`) must be `true` for `http://` URLs. The URL is validated against an SSRF guard. Exceeding the per-user cap returns `409`.

**Response** (`201`): the webhook object, including the `secret` field **once**:

```json
{
  "id": 1,
  "user_id": 42,
  "name": "n8n pipeline",
  "url": "https://hooks.example.com/speakr",
  "allow_http": false,
  "events": ["recording.transcription.completed"],
  "enabled": true,
  "auto_paused": false,
  "consecutive_failures": 0,
  "created_at": "2024-01-15T10:00:00Z",
  "updated_at": "2024-01-15T10:00:00Z",
  "last_delivery_at": null,
  "secret": "xK9...copy-me-now..."
}
```

### Get Webhook

```http
GET /api/v1/webhooks/{id}
```

**Scope:** `webhooks`

Returns the webhook object (without the secret).

### Update Webhook

```http
PATCH /api/v1/webhooks/{id}
```

**Scope:** `webhooks`

**Request Body** (all fields optional):

```json
{
  "name": "Updated name",
  "url": "https://hooks.example.com/v2",
  "events": ["recording.transcription.completed", "recording.deleted"],
  "allow_http": false,
  "enabled": true
}
```

When provided, `events` must be a non-empty array of known event types. Setting `enabled: true` also clears the `auto_paused` flag. Returns the updated webhook.

### Delete Webhook

```http
DELETE /api/v1/webhooks/{id}
```

**Scope:** `webhooks`

Returns `204 No Content`.

### Rotate Secret

```http
POST /api/v1/webhooks/{id}/rotate-secret
```

**Scope:** `webhooks`

Generates a fresh HMAC secret and returns the webhook object with the new `secret` included once. Existing deliveries already signed with the old secret are not re-signed.

### Test Webhook

```http
POST /api/v1/webhooks/{id}/test
```

**Scope:** `webhooks`

Enqueues a synthetic `webhook.test` delivery against this single webhook so you can verify reachability before subscribing to production events. The webhook must be enabled (otherwise `409`).

**Response** (`202`): the created delivery object (see below).

### List Deliveries

```http
GET /api/v1/webhooks/{id}/deliveries
```

**Scope:** `webhooks`

**Query Parameters:**

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `limit` | integer | 50 | Max deliveries to return (1–200) |

**Response:**

```json
{
  "deliveries": [
    {
      "id": 1001,
      "webhook_id": 1,
      "event_id": "550e8400-e29b-41d4-a716-446655440000",
      "event_type": "recording.transcription.completed",
      "attempt_count": 1,
      "status": "success",
      "response_status": 200,
      "response_body_preview": "{\"ok\":true}",
      "error_message": null,
      "next_retry_at": null,
      "created_at": "2024-01-16T09:30:00Z",
      "delivered_at": "2024-01-16T09:30:01Z"
    }
  ],
  "limit": 50
}
```

Delivery `status` is one of `pending`, `success`, `failed` (retryable), `permanent_failure` (retries exhausted or non-retryable), or `refused` (not sent, because the recording is no longer shared with you).

### Get Delivery

```http
GET /api/v1/webhooks/{id}/deliveries/{delivery_id}
```

**Scope:** `webhooks`

Returns a single delivery. This response additionally includes the full serialized `payload` (the exact JSON body that was/will be POSTed) for debugging.

### Replay Delivery

```http
POST /api/v1/webhooks/{id}/deliveries/{delivery_id}/replay
```

**Scope:** `webhooks`

Re-enqueues the delivery as a brand-new attempt with the same payload (with a fresh `event_id` and timestamp, plus a `replayed_from` reference to the original). Returns the new delivery object with `202`. If the event is about a recording that is no longer shared with you, the new delivery has the status `refused` and is not sent.

---

## Error Responses

All endpoints return consistent error responses:

```json
{
  "error": "Error message description",
  "code": "insufficient_scope"
}
```

`error` is written in the interface language of the account that owns the token (Account > Interface Language), and in English when none is set. `code` is a machine-readable value that is the same in every language, for example `insufficient_scope`, `invalid_parameter` or `not_found`. A client is built on `code` and the HTTP status, not on the text of `error`. Errors that pass on the text of an unexpected exception carry no `code`.

**Common HTTP Status Codes:**

| Code | Description |
|------|-------------|
| `200` | Success |
| `201` | Created |
| `400` | Bad Request - Invalid parameters |
| `401` | Unauthorized - Invalid or missing token |
| `403` | Forbidden - You can see the recording but this request needs more (edit access, ownership, a target folder), or the token lacks a scope (`insufficient_scope`) |
| `404` | Not Found - Resource doesn't exist. A recording you cannot see gets the same answer as an id that does not exist, in single and batch requests |
| `429` | Too Many Requests - Rate limit reached; wait `Retry-After` seconds |
| `500` | Internal Server Error |

---

## Rate Limits

Requests made with an API token are held by two limits for each kind of request. Both are counted separately for each endpoint:

- **Token limit.** Each token has its own budget, so two integrations with their own tokens do not share it.
- **Account limit.** On each endpoint, all tokens of one account draw on one budget, so a further token adds no throughput there.

| Kind | Endpoints | Token limit | Account limit |
|------|-----------|-------------|---------------|
| Read | Endpoints that need only `read` | 120 requests/minute (`API_TOKEN_RATE_LIMIT_READ`) | 240 requests/minute (`API_USER_RATE_LIMIT_READ`) |
| Write | Endpoints that need `write`, `upload`, `share`, `delete`, `webhooks` or `account` | 30 requests/minute (`API_TOKEN_RATE_LIMIT_WRITE`) | 60 requests/minute (`API_USER_RATE_LIMIT_WRITE`) |
| Process | Endpoints that need `process` | 10 requests/minute (`API_TOKEN_RATE_LIMIT_PROCESS`) | 20 requests/minute (`API_USER_RATE_LIMIT_PROCESS`) |
| Voice | [Identify Voices](#identify-voices) | 20 requests/minute (`API_TOKEN_RATE_LIMIT_VOICE`) | 40 requests/minute (`API_USER_RATE_LIMIT_VOICE`) |

An account limit that is not set is twice the token limit of the same kind, so a client with a single token is held by its token limit. Because both limits are per endpoint, a client that polls several endpoints, such as a mail client during a sync, is never refused by the account limit while each endpoint stays within its token limit. The limits apply to full-access and scoped tokens alike. A request that the token limit refuses does not count against the account limit.

A request over a limit gets `429` with a `Retry-After` header in seconds. The body names the limit that ran out:

```json
{
  "error": "Rate limit reached for your account: 240 per minute (read requests on this endpoint), shared by all your API tokens.",
  "code": "account_rate_limit_exceeded",
  "limit": "240 per 1 minute"
}
```

`code` is `token_rate_limit_exceeded` for the token limit and `account_rate_limit_exceeded` for the account limit. Responses also carry `X-RateLimit-Limit`, `X-RateLimit-Remaining` and `X-RateLimit-Reset`; while no limit is exceeded, these headers describe the token limit only. Base a client on the `429` body, not on the header values.

Requests from the web interface keep the per-address limits of the application (1000 per hour and 5000 per day). The [ASR Voice Recorder upload](#asr-voice-recorder-upload) carries its token in the form body, so neither limit applies to it; that endpoint keeps its own per-address limit.

**Several worker processes.** By default the counters are kept in the memory of each worker process. The standard image starts three gunicorn workers, so each limit, the login and registration limits included, is in effect up to about three times its configured value. With `RATELIMIT_STORAGE_URI` set to a Redis or Valkey server, the limits are exact. The image includes the Redis client. The server is run as a separate container, for example in the same Docker Compose file as Speakr:

```yaml
  redis:
    image: redis:7.4-alpine
    restart: unless-stopped
```

with `RATELIMIT_STORAGE_URI=redis://redis:6379/0` in `.env`. The counters need no persistence, so no volume is required. While the server is unreachable, counting falls back to the memory of each process and requests are served as before. A Memcached URI (`memcached://`) is also accepted, in an image with the `pymemcache` package added; Speakr does not start with a backend URI whose client is missing.

---

## Integration Examples

### Python SDK Pattern

```python
import requests

class SpeakrAPI:
    def __init__(self, base_url, token):
        self.base_url = base_url.rstrip('/')
        self.session = requests.Session()
        self.session.headers['Authorization'] = f'Bearer {token}'

    def get_stats(self):
        return self.session.get(f'{self.base_url}/api/v1/stats').json()

    def list_recordings(self, status='all', page=1):
        return self.session.get(
            f'{self.base_url}/api/v1/recordings',
            params={'status': status, 'page': page}
        ).json()

    def get_transcript(self, recording_id, format='text'):
        return self.session.get(
            f'{self.base_url}/api/v1/recordings/{recording_id}/transcript',
            params={'format': format}
        ).json()

# Usage
api = SpeakrAPI('https://speakr.example.com', 'YOUR_TOKEN')
stats = api.get_stats()
print(f"Total recordings: {stats['recordings']['total']}")
```

### n8n Workflow

1. Use **HTTP Request** node
2. Set **Method** to `GET`
3. Set **URL** to `https://your-instance/api/v1/recordings`
4. In **Authentication**, select **Header Auth**
5. Add header: `Authorization` = `Bearer YOUR_TOKEN`

### Zapier Integration

Use the **Webhooks by Zapier** app with:

- **Trigger**: Custom webhook
- **Action**: GET request to `/api/v1/recordings`
- **Headers**: `Authorization: Bearer YOUR_TOKEN`

---

Next: Learn about [API Tokens](api-tokens.md) for authentication setup.
