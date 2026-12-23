# Meeting bots

A meeting bot joins a Teams, Zoom, Google Meet or Webex meeting under a visible name, records the audio and leaves. The audio is stored as a new recording of the user who sent the bot and goes through the normal transcription and summary steps, with the meeting date and the platform filled in. The user's side is described in [Recording meetings with a bot](../user-guide/meeting-bots.md).

Speakr does not run the bot itself. Each bot needs a headless browser or a platform SDK, up to 4 CPU cores and 4 GiB of memory, and the platforms change their web clients often. Speakr therefore connects to a self-hosted meeting-bot service that the administrator runs, in the same way as it connects to a transcription service. Two services are supported:

| | Vexa | Attendee |
|---|---|---|
| Source | [github.com/Vexa-ai/vexa](https://github.com/Vexa-ai/vexa) | [github.com/attendee-labs/attendee](https://github.com/attendee-labs/attendee) |
| License | Apache-2.0 | Elastic-2.0 (source available; no hosting for third parties) |
| Platforms | Google Meet, Teams, Zoom (web client) | Zoom (official SDK), Google Meet, Teams, Webex |
| Chat notice on join | Google Meet only | All platforms |
| Bot picture | No (camera off) | Yes |
| Deployment | Vexa Lite: one container plus PostgreSQL and a storage container | Django, PostgreSQL, Redis and an S3-compatible store; Kubernetes for concurrent bots |

Vexa Lite is the simpler choice for a single server, and the setup below uses it. Attendee is the choice for Zoom through the official SDK and for Webex.

## Recording law and meeting policies

Recording laws and the policies of the meeting's organiser apply to every recording a bot makes. Many jurisdictions require the consent of every participant. The bot joins under a name that always contains a word such as "recorder", and where the service supports it, the bot posts a chat notice on joining: "Speakr is recording this meeting for <user name>."

A bot can be held in the lobby or refused:

- **Teams.** A bot joins as a browser guest (with Attendee, optionally as a signed-in Microsoft 365 account). Tenants can block guests, and since November 2026 the default `ExternalBotAccessMode` policy holds detected bots in the lobby until someone admits them. A bot registered through the user's own Entra app is not supported: that route needs a Graph media bot on Windows Server in Azure, which neither service offers.
- **Zoom.** Since 2 March 2026 a bot built on the Zoom Meeting SDK needs an OBF or ZAK token to join meetings outside its own account (Attendee). A web-client bot (Vexa) joins as a guest and can be held in the waiting room.
- **Google Meet.** A bot joins as a guest and must be admitted unless the meeting lets anyone with the link join. Google refuses guest browsers from many servers with the message "You can't join this video call" (Vexa issues [#2059](https://github.com/Vexa-ai/vexa/issues/2059) and [#2080](https://github.com/Vexa-ai/vexa/issues/2080)). In that case the bot ends with **Could not join the meeting**, and no setting in Speakr changes this. The Google Meet Media API, which some services use, ends on 15 January 2027; neither supported service depends on it.
- **Webex.** Attendee only.

## Setup with Vexa Lite

The steps below run Vexa Lite next to Speakr on one Docker host. They need Docker, `git` and `make`, and about 4 CPU cores and 4 GiB of memory for each bot that may be in a meeting at the same time.

### 1. Get Vexa

Clone the repository and check out a release tag:

```bash
git clone https://github.com/Vexa-ai/vexa.git
cd vexa
git checkout v0.12.28
```

### 2. Write Vexa's `.env`

Create `.env` in the root of the repository:

```bash
# The admin secret of Vexa: a long random value, for example from `openssl rand -hex 32`
ADMIN_TOKEN=<long random value>
# Keep the audio of every meeting, so that Speakr can download it
RECORDING_ENABLED=true
# Speakr transcribes the audio; Vexa needs no transcription service
TRANSCRIPTION_SERVICE_URL=
TRANSCRIPTION_SERVICE_TOKEN=
IMAGE_TAG=v012
```

Protect the file with `chmod 600 .env`.

### 3. Start Vexa Lite

```bash
HOME=$(mktemp -d) make lite
```

The command starts three containers on the Docker network `vexa-lite-net`: `vexa-lite` (the API, the bots and their browsers), `vexa-lite-postgres` and `vexa-lite-storage`. The audio is kept in the Docker volume `vexa-lite-storagedata`.

!!! warning "Credentials of the host user"
    When the user who runs `make` has a Claude Code credentials file (`~/.claude/.credentials.json`), Vexa Lite mounts it into its container for Vexa's own agent feature. Speakr does not use that feature. `HOME=$(mktemp -d)` in the command above keeps the file out of the container.

Vexa Lite publishes three ports on the host: the API on **8056**, which Speakr uses, and a terminal on 3001 and an agent API on 8100, which Speakr does not use. Close 3001 and 8100 to other machines with the host's firewall.

Stop Vexa Lite with `make lite-down`. The data volumes are kept.

### 4. Create a Vexa user and an API key for Speakr

Vexa's user administration answers only inside the container. With `ADMIN_TOKEN` set to the value from `.env`, create a user:

```bash
export ADMIN_TOKEN=<the value from .env>
docker exec -e ADMIN_TOKEN vexa-lite sh -c 'curl -s -X POST localhost:8001/admin/users \
  -H "X-Admin-API-Key: $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d "{\"email\":\"speakr@example.com\",\"name\":\"Speakr\",\"max_concurrent_bots\":2}"'
```

The answer contains the user's `id`. Create an API key for that user, with `<id>` replaced by that number:

```bash
docker exec -e ADMIN_TOKEN vexa-lite sh -c 'curl -s -X POST "localhost:8001/admin/users/<id>/tokens?scopes=bot,tx" \
  -H "X-Admin-API-Key: $ADMIN_TOKEN"'
```

The answer contains the key in `token`. `max_concurrent_bots` is Vexa's own limit for this user, in addition to the limits in Speakr below; set it to at least the value of `meeting_bot_max_concurrent`.

### 5. Connect Speakr

Add these lines to Speakr's `.env`:

```bash
MEETING_BOT_PROVIDER=vexa
# The address of Vexa's API as the Speakr container reaches it
MEETING_BOT_API_URL=http://<address of the Docker host>:8056
MEETING_BOT_API_KEY=<the token from step 4>
```

Recreate the Speakr container so that it reads the new values: `docker compose up -d --force-recreate`.

The address must work from inside the Speakr container. The Docker host's LAN address works with the published port 8056. Alternatively, connect the Speakr container to Vexa's network (`docker network connect vexa-lite-net <speakr container>`) and use `http://vexa-lite:8056`.

### 6. Test the connection

Open **Admin → System Settings**. The **Meeting bot** panel names the service; **Test connection** makes a read-only call to it and reports whether it answered. A failure means that the address is not reachable from the Speakr container or that the key is wrong.

### 7. Allow users to send bots

The permission is per user and off by default, because each bot uses server resources and records other people. In **Admin → User management**, edit a user and turn on **Can record meetings with the bot**. Users without the permission do not see the **Record a meeting** tab.

## Setup with Attendee

Follow Attendee's own deployment guide in the `docs/` folder of [its repository](https://github.com/attendee-labs/attendee). Create a project and an API key, and copy the project's webhook secret from **Settings → Webhooks**. Speakr asks for audio only (MP3) and turns Attendee's transcription off for every bot. Then set in Speakr's `.env`:

```bash
MEETING_BOT_PROVIDER=attendee
MEETING_BOT_API_URL=http://<attendee address>:8000
MEETING_BOT_API_KEY=<the API key>
MEETING_BOT_WEBHOOK_SECRET=<the project's webhook secret>
```

Continue with steps 6 and 7 above.

## Reference

### Environment variables

These are read at startup; a change needs a recreated container.

| Variable | Value |
|---|---|
| `MEETING_BOT_PROVIDER` | `vexa` or `attendee`; empty turns meeting bots off |
| `MEETING_BOT_API_URL` | The service's API address as the Speakr container reaches it |
| `MEETING_BOT_API_KEY` | The API key of the service |
| `MEETING_BOT_WEBHOOK_SECRET` | The secret that signs the service's webhooks (optional) |
| `MEETING_BOT_POLL_INTERVAL_SECONDS` | Seconds between two polls of an active bot, default 30 |

`MEETING_BOT_API_URL` is an `http://` or `https://` address, with a port and a path prefix when the service needs them. A LAN address, a Docker service name and `localhost` are accepted. A user name and a password in the address (`http://user:password@host:8056`, for a service behind a proxy that asks for them) are accepted and are sent only to that address.

An address with a query string (`?...`) or a fragment (`#...`) is refused, and so is a cloud metadata or link-local address (`169.254.x.x`, `fe80::...`). Speakr then writes one warning to the log at startup. The warning begins with `MEETING_BOT_API_URL was refused:` and names the reason, without the address. Meeting bots stay off until the setting is corrected.

The API key is sent only to `MEETING_BOT_API_URL`. When the service stores a recording on another host (for example object storage on the LAN or on the Docker network), Speakr downloads it from there without the key, over HTTP or HTTPS, through at most five redirects. A download address that is a cloud metadata or link-local address is refused, and the download job fails with `recording download URL was refused`.

### Status updates: polling and webhooks

Speakr polls every bot that has not ended, every `MEETING_BOT_POLL_INTERVAL_SECONDS`. Polling needs no setup and works when the service cannot reach Speakr; a state change then shows up to one poll interval late.

With webhooks, a state change arrives at once. The webhook address is `<APP_BASE_URL>/api/meeting-bots/webhook/<provider>`, for example `https://speakr.example.com/api/meeting-bots/webhook/vexa`. A webhook whose signature does not match `MEETING_BOT_WEBHOOK_SECRET` is refused.

- **Attendee:** the address is sent with each bot when `APP_BASE_URL` and the webhook secret are both set.
- **Vexa:** Vexa refuses webhook addresses on private networks for its users. On a private network, set Vexa's system webhook (`VEXA_SYSTEM_WEBHOOK_URL`, `VEXA_SYSTEM_WEBHOOK_SECRET`, `VEXA_SYSTEM_WEBHOOK_ALLOW_PRIVATE_HTTP=true`) to the Speakr address, or rely on polling alone.

### When the bot leaves an open call (Vexa)

When a meeting is ended for everyone, the bot leaves at once. When the last participant only leaves the call, the call stays open. The bot then leaves after 10 minutes of silence, which is Vexa's default, and the recording is added to Speakr after that.

To change the time, set `BOT_ALONE_SILENCE_WINDOW_MS` in Vexa's `.env` (not in Speakr's). The value is in milliseconds, for example 3 minutes:

```bash
BOT_ALONE_SILENCE_WINDOW_MS=180000
```

Then recreate the Vexa container with the start command from step 3 while no bot is in a meeting. The new time applies to every bot sent after that.

The time counts silence, not the number of participants. With a short time, the bot can leave a meeting during a long pause.

### Settings in Admin → System Settings

These apply without a restart. A saved value takes precedence over the environment variable of the same name.

| Setting | Variable | Default | Meaning |
|---|---|---|---|
| `meeting_bot_max_minutes` | `MEETING_BOT_MAX_MINUTES` | 180 | The bot leaves after this many minutes; the audio up to then is kept |
| `meeting_bot_max_concurrent` | `MEETING_BOT_MAX_CONCURRENT` | 2 | Bots in meetings at the same time on this server |
| `meeting_bot_max_per_user` | `MEETING_BOT_MAX_PER_USER` | 1 | Bots in meetings at the same time for one user |
| `meeting_bot_default_name` | `MEETING_BOT_DEFAULT_NAME` | Speakr recorder | The bot name the form starts with when the user set none |
| `meeting_bot_image` | `MEETING_BOT_IMAGE` | on | Whether the bot shows the Speakr picture as its camera image (Attendee) |

Before a bot is sent, the user's storage quota, the monthly transcription budget and the two concurrency limits are checked. A refused request names the reason in the form.

### Jobs and monitoring

When the service has the audio ready, Speakr downloads it with a **Meeting audio download** job (`meeting_bot_fetch`) in the Conversion and trim queue. The **Jobs** tab shows the number of active bots on the **Meeting bots** line of that queue. The recording then goes through transcription and summary like an upload.

## Outlook calendar

Users who may send meeting bots can connect their Outlook calendar in **Account settings → Calendar**. Speakr then reads the next hours of their calendar every minute and sends the bot about a minute before each meeting they chose (all online meetings they accepted or organize, those they organize, those organized inside the organization, or accepted ones with a keyword), in their name: the permission, the storage quota, the transcription budget and the two concurrency limits are checked as for a bot sent by hand. The recording belongs to the user whose calendar it is.

### App registration in Microsoft Entra ID

1. In the Entra admin center, **App registrations → New registration**. Name it, for example *Speakr calendar*; supported account types: **Accounts in this organizational directory only**.
2. Under **Redirect URI**, choose the platform **Web** and enter `<APP_BASE_URL>/calendar/microsoft/callback`, for example `https://speakr.example.com/calendar/microsoft/callback`.
3. **API permissions → Add a permission → Microsoft Graph → Delegated permissions**: `Calendars.Read` and `offline_access`. Remove `User.Read` if it was added by default; Speakr does not need it. Then **Grant admin consent** for the tenant, so users are not asked to consent one by one.
4. **Certificates & secrets → New client secret**. Note its value and when it expires: when it has expired, no calendar is read until a new secret is set.
5. Set the variables below and recreate the Speakr container.

| Variable | Value |
|---|---|
| `MS_CALENDAR_TENANT_ID` | Directory (tenant) ID, from the overview of the app |
| `MS_CALENDAR_CLIENT_ID` | Application (client) ID |
| `MS_CALENDAR_CLIENT_SECRET` | The client secret (or `MS_CALENDAR_CLIENT_SECRET_FILE`) |
| `MS_CALENDAR_REDIRECT_URI` | Only when the registered address is not `<APP_BASE_URL>/calendar/microsoft/callback` |
| `MEETING_CALENDAR_SYNC_INTERVAL_SECONDS` | Seconds between two reads of the calendars, default 60 |
| `MEETING_CALENDAR_LOOKAHEAD_HOURS` | Hours read ahead and listed, default 12, at most 168 (a week); a higher value counts as 168. Every calendar is read for the whole time on each pass |
| `MEETING_CALENDAR_INTERNAL_DOMAINS` | Domains whose organizers count as internal, comma-separated; default the domain of each connected mailbox. A mailbox at a public mail service such as outlook.com or gmail.com has no internal domain by default |

The **Calendar** tab appears for a user only when the three `MS_CALENDAR_` values are set, meeting bots work, the user has **Can record meetings with the bot**, and `meeting_calendar_enabled` is on.

| Setting | Variable | Default | Meaning |
|---|---|---|---|
| `meeting_calendar_enabled` | `MEETING_CALENDAR_ENABLED` | on | Whether users can connect their calendar. Off: no calendar is read and no bot is sent from one; connections are kept |
| `meeting_calendar_lead_seconds` | `MEETING_CALENDAR_LEAD_SECONDS` | 60 | Seconds before the start at which the bot is sent |

### Personal Microsoft accounts

The steps above are for work and school accounts of one organization. For personal accounts (outlook.com, hotmail.com, live.com), change the following:

| Who connects a calendar | Supported account types in step 1 | `MS_CALENDAR_TENANT_ID` |
|---|---|---|
| Personal accounts only | **Personal Microsoft accounts only** | `consumers` |
| Work, school and personal accounts | **Accounts in any organizational directory and personal Microsoft accounts** | `common` |

- An app can be registered only in a Microsoft Entra directory. A personal account without a directory gets one by signing up for Azure at no charge.
- **Grant admin consent** does not apply to personal accounts. Each user is asked for consent when they connect their calendar.

### How it works

- Sign-in is the OAuth 2.0 authorization code flow with PKCE. Speakr stores the refresh token encrypted with a key derived from `SECRET_KEY`. When `SECRET_KEY` changes, every user has to connect again.
- When Microsoft no longer accepts a token (revoked, expired after a long pause, password reset), the connection shows **Connect again** and the audit log has `calendar.reauth_required`.
- Speakr reads `calendarView` of the user's default calendar from Microsoft Graph, for the coming `MEETING_CALENDAR_LOOKAHEAD_HOURS`. The meeting link is the event's online meeting link, else a link of the location or the text; it is accepted only for the platform hosts of meeting bots, and it is never stored or logged.
- For the list of coming meetings, Speakr stores the title, the time, the organizer and the attendees (names, else addresses; no rooms) of each meeting it reads. Only the user whose calendar it is sees them. They are removed a week after the meeting, and at once when the user disconnects the calendar or the account is deleted; they are not logged and not in the audit log.
- One pass reads at most 500 events of a calendar, the earliest first. Meetings beyond that are not taken for removed; they are read when they come closer.
- One meeting of a calendar gets one bot. When several users connect their calendars and the same meeting is chosen in each, every one of them gets a bot and a recording of their own. A moved meeting gets one at its new start; a cancelled, declined or removed meeting gets none. A refusal that can pass (the bot limits, the service) is tried again on every pass until 15 minutes after the start.
- After three bots of a series in a row were not admitted, the series is paused (`calendar.series_paused`) until the user resumes it.
- Each bot is recorded as `meeting_bot.created` with `origin` `calendar`.

## Troubleshooting

| What happens | Cause and remedy |
|---|---|
| **Test connection** fails | `MEETING_BOT_API_URL` is not reachable from inside the Speakr container, or the key is wrong. Vexa's API documentation at `<MEETING_BOT_API_URL>/docs` loads from inside the container when the address is right: `docker exec <speakr container> python -c "import urllib.request as u; print(u.urlopen('<MEETING_BOT_API_URL>/docs').status)"`. |
| A user sees no **Record a meeting** tab | `MEETING_BOT_PROVIDER` is empty, or the user does not have **Can record meetings with the bot**, or `MEETING_BOT_API_URL` is empty or was refused. In the last case the log has a line that begins with `MEETING_BOT_API_URL was refused:`. |
| "All meeting bots of this server are in use" | `meeting_bot_max_concurrent` is reached, or Vexa's `max_concurrent_bots` of the Speakr user is lower. |
| The bot stays at **Waiting to be admitted** | The meeting holds the bot in the lobby. Someone in the meeting admits it under its name. |
| The meeting view still shows **Joining** or **Waiting to be admitted** after the bot was admitted | The state is read from the service every `MEETING_BOT_POLL_INTERVAL_SECONDS` (default 30), so a change is shown up to that many seconds late. The recording is not affected: the audio and the start time are those of the service. For a shorter delay, lower the interval (5 at the least) or set up webhooks. See [Status updates](#status-updates-polling-and-webhooks). |
| **Not admitted to the meeting** | Nobody admitted the bot before the service gave up. |
| **Could not join the meeting** | The platform refused the bot before the lobby, as Google Meet often does (see above). |
| **Blocked by the meeting's policy** | The organiser's tenant or account does not allow guests or bots. |
| **Error of the meeting bot service** | The service failed. `docker logs vexa-lite` shows the cause with Vexa. |

## Privacy

- A meeting link can contain a passcode. Speakr keeps it only while the bot is active and deletes it when the bot ends. It is never written to the log, shown to administrators or sent in a webhook.
- The service's identifier of a bot is never shown or logged.
- An ended bot stays in the user's history list for seven days and is then removed. The recording stays like any other recording.
- The audio also stays in the meeting-bot service's storage (with Vexa Lite, the volume `vexa-lite-storagedata`) until it is removed there.
- User webhooks receive `meeting_bot.started`, `meeting_bot.recording`, `meeting_bot.ended` and `meeting_bot.failed` (see [Webhooks](webhooks.md)); the audit log records `meeting_bot.created`, `meeting_bot.left` and `meeting_bot.failed` (see [Audit log](audit-log.md)).
