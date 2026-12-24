# Meeting bots

A meeting bot joins a Teams, Zoom, Google Meet or Webex meeting under a visible name, records the audio and leaves. One bot is sent to a meeting, also when several users ask for it. The number of bots a server needs is described in [Number of bots](#number-of-bots). The audio is stored as a new recording of the user who sent the bot and goes through the normal transcription and summary steps, with the meeting date and the platform filled in. The user's side is described in [Recording meetings with a bot](../user-guide/meeting-bots.md).

Speakr does not run the bot itself. Each bot needs a headless browser or a platform SDK, and the platforms change their web clients often. Speakr therefore connects to a self-hosted meeting-bot service that the administrator runs, in the same way as it connects to a transcription service. Two services are supported:

| | Vexa | Attendee |
|---|---|---|
| Source | [github.com/Vexa-ai/vexa](https://github.com/Vexa-ai/vexa) | [github.com/attendee-labs/attendee](https://github.com/attendee-labs/attendee) |
| License | Apache-2.0 | Elastic-2.0 (source available; no hosting for third parties) |
| Platforms | Google Meet, Teams, Zoom (web client) | Zoom (official SDK), Google Meet, Teams, Webex |
| Chat notice on join | Google Meet only | All platforms |
| Bot picture | No (camera off) | Yes |
| Resources for each bot | 1 CPU core and about 1.1 GiB of memory, at most 1.5 cores and 2.5 GiB (see [Number of bots](#number-of-bots)) | 4 CPU cores and 4 GiB of memory (the defaults of `BOT_CPU_REQUEST` and `BOT_MEMORY_REQUEST`) |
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

The steps below run Vexa Lite next to Speakr on one Docker host. They need Docker, `git` and `make`, and at least 1.5 CPU cores and 2.5 GiB of memory for each bot that may be in a meeting at the same time, in addition to the services of Vexa itself.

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

The permission is per user and off by default, because each bot uses server resources and records other people. In **Admin → User management**, edit a user and turn on **Can record meetings with the bot**. Users without the permission do not see the **Record a meeting** tab. When you turn the permission off, the calendar connection of the user is removed with its tokens and the stored meetings. Turning the permission on again does not restore the connection; the user connects the calendar again.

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

### Silence limit in an open call (Vexa)

When a meeting is ended for everyone, the bot leaves at once. When the last participant leaves without ending the meeting, the call is still open. The bot then leaves after 10 minutes of silence (Vexa's default), and the recording is added to Speakr afterwards.

To change the time, set `BOT_ALONE_SILENCE_WINDOW_MS` in Vexa's `.env` (not in Speakr's). The value is in milliseconds, for example 3 minutes:

```bash
BOT_ALONE_SILENCE_WINDOW_MS=180000
```

Then recreate the Vexa container with the start command from step 3 while no bot is in a meeting. The new time applies to bots sent after the change.

In a Teams call that all participants have left, a bot of Vexa 0.12.28 can stay longer than this time ([Vexa issue 1377](https://github.com/Vexa-ai/vexa/issues/1377)). The recording then ends at the time limit of Speakr, or when **Leave meeting** is selected.

Only silence is measured, regardless of the number of participants. With a short time, the bot can leave a meeting during a long pause.

### Settings in Admin → System Settings

These apply without a restart. A saved value takes precedence over the environment variable of the same name.

| Setting | Variable | Default | Meaning |
|---|---|---|---|
| `meeting_bot_max_minutes` | `MEETING_BOT_MAX_MINUTES` | 180 | The bot leaves after this many minutes; the audio up to then is kept |
| `meeting_bot_max_concurrent` | `MEETING_BOT_MAX_CONCURRENT` | 2 | Bots in meetings at the same time on this server |
| `meeting_bot_max_per_user` | `MEETING_BOT_MAX_PER_USER` | 1 | Bots in meetings at the same time for one user |
| `meeting_bot_default_name` | `MEETING_BOT_DEFAULT_NAME` | Speakr recorder | The bot name the form starts with when the user set none |
| `meeting_bot_image` | `MEETING_BOT_IMAGE` | on | Whether the bot shows the Speakr picture as its camera image (Attendee) |
| `meeting_bot_shared_recording` | `MEETING_BOT_SHARED_RECORDING` | on | Whether users who ask for a bot in the same meeting get one shared recording, or a separate recording each (see [Several users in one meeting](#several-users-in-one-meeting)) |

Before a bot is sent, the user's storage quota, the monthly transcription budget and the two concurrency limits are checked. A refused request names the reason in the form.

### Several users in one meeting

One bot is in a meeting at a time, whatever the number of users who ask. The second user sees that a bot is already in the meeting, but not the name of the sender. The host admitted the bot for the first user, so the meeting link alone does not give the recording:

- **Same calendar invitation.** A user joins the request without a question when both users have connected their calendars and the same invitation is in both. Both users must have accepted the invitation, or organize the meeting. A request from a connected calendar then joins by itself.
- **All other users** can ask for the recording. The person who sent the bot sees the name of the user who asks, in the processing queue and in the meeting view, and selects **Accept** or **Decline**. When that person has left the meeting, the others who still hold the bot can answer as well. When the recording exists, its owner answers. Before the answer, the user who asks is told nothing about the meeting or the recording, and the bot does not stay for that user.
- A request can be answered until the bot is removed from the history, seven days after the end. A user can ask twice for the same bot, and not again after an answer.
- **Separate bot.** A user who waits for an answer or was declined can select **Send a separate bot**. This bot joins the meeting in addition to the first one, and the host must admit this bot as well. A separate bot counts toward the limits like any other bot. Other users do not find a separate bot by the meeting link; users with the same calendar invitation as the sender join the request. Vexa allows one bot in a meeting at a time. With Vexa, a separate bot is therefore refused while the first bot is in the meeting, with the message "The meeting-bot service allows one bot in this meeting." The host can decline or remove the first bot. Another bot can be sent afterwards.
- **Calendars.** A connected calendar whose user was not accepted sends a bot of its own as soon as the first bot has left the meeting or could not join, until 15 minutes after the start.
- After the owner has deleted the recording, joining the request or asking for the recording is no longer possible.

The user who sent the bot, and the owner of the recording, see the names of all users who receive the recording or asked for it. The others do not see each other. Only users with the permission **Can record meetings with the bot** can join or ask.

| | `meeting_bot_shared_recording` on (default) | off |
|---|---|---|
| Recordings | One, shared with everybody who asked | One for each user who asked, from the same audio |
| Owner | The organizer of the meeting if the organizer asked, otherwise the first user who asked | Each user |
| Transcription, storage and budget | Once, counted for the owner | For each user separately |
| Title, folder, tags and notes | Those of the owner. Notes and personal tags of the others stay personal; their folder and group tags are not applied | Those of each user |

- The shares are ordinary internal shares with permission to edit and without permission to share. The owner can change or end them. They are recorded in the audit log as `share.internal.created` with the actor `system`.
- Internal sharing (`enable_internal_sharing`) must be on for a shared recording. While it is off, each user gets a separate recording.
- The organizer is known only from connected calendars. The event of the organizer must have this meeting as its own online meeting; a link in the location or the text does not count. The calendar of the user who sent the bot must name the same organizer. The owner is decided once, when the audio is ready, and does not change afterwards.
- The invitations are compared by the ID that Outlook gives to an event (`iCalUId`). The ID is not part of the meeting link. A user who has a copy of the invitation, for example as a forwarded calendar file, can import an event with the same ID and then joins without a question.
- **Leave meeting** ends the request of one user. The bot leaves when all users who asked have left, when the meeting ends or at the time limit.
- A joined request counts toward `meeting_bot_max_per_user` until the user leaves, but not toward `meeting_bot_max_concurrent`.
- The bot has the name that the first user chose, and the chat notice names the first user.

The meeting is recognized from the platform and the meeting ID in the link, so links with a different passcode, host or tenant lead to the same bot. A Teams meeting has two kinds of links, with a thread ID and with a number, and the two links cannot be recognized as the same meeting. For two such links, two bots can be sent. If the second bot is refused by the meeting-bot service because the first one is in the meeting, the second user is offered to join the request or to ask for the recording.

### Number of bots

One bot is needed for each meeting that is recorded, not for each user. Three limits apply, and the lowest one decides:

| Limit | Where | Default |
|---|---|---|
| Bots in meetings at the same time on this server | `meeting_bot_max_concurrent` in Speakr | 2 |
| Bots in meetings at the same time for one user | `meeting_bot_max_per_user` in Speakr | 1 |
| Bots at the same time for the account that Speakr uses | `max_concurrent_bots` of the Vexa user (see [step 4](#4-create-a-vexa-user-and-an-api-key-for-speakr)) | 3 |

The limit in Vexa must be at least as high as `meeting_bot_max_concurrent`. Otherwise the additional bots are refused by Vexa.

**Guaranteed availability.** Set `meeting_bot_max_concurrent` and `max_concurrent_bots` to the number of users who may send bots. A bot is then available for every user at any time, as long as each user records one meeting at a time.

**Estimate.** Fewer bots are usually enough, because not all users are in separate meetings at the same time. The table shows the number of bots that covers 99% of the busiest hours. The meetings are assumed to be independent of each other. When most meetings start at the same time of day, use a higher share.

| Users who may send bots | 10% of them in separate meetings | 20% | 30% |
|---|---|---|---|
| 10 | 4 | 5 | 7 |
| 25 | 6 | 10 | 13 |
| 50 | 10 | 17 | 23 |
| 100 | 18 | 30 | 41 |
| 250 | 37 | 65 | 92 |

**Advance warning.** When the coming meetings in the connected calendars need more bots at the same time than a limit in Speakr allows, administrators see a line with the time and the numbers. The line is shown in **Admin → System Settings**, next to the meeting bot, and in **System Statistics**. The line contains no names and no titles. Bots that are sent by hand cannot be foreseen and are not included. A user whose own meetings overlap sees in the list of coming meetings that a bot may not be available.

**Resources with Vexa.** Vexa's [guide for Kubernetes](https://docs.vexa.ai/deployment-kubernetes) reserves 1 CPU core and about 1.1 GiB of memory for each bot, with a limit of 1.5 cores and 2.5 GiB. A Teams meeting can need more than 2 GiB for a short time. Each bot also needs 2 GiB of shared memory (`/dev/shm`).

| Bots at the same time | Suitable deployment of Vexa |
|---|---|
| 1, at most 2 | Vexa Lite. All bots share one display, and one browser session at a time is recommended by Vexa. |
| More, on one server | Docker Compose, with a container for each bot |
| Many | Kubernetes, with a pod for each bot |

Speakr was tested with Vexa Lite.

### Jobs and monitoring

When the service has the audio ready, Speakr downloads it with a **Meeting audio download** job (`meeting_bot_fetch`) in the Conversion and trim queue. The **Jobs** tab shows the number of active bots on the **Meeting bots** line of that queue. The recording then goes through transcription and summary like an upload.

## Outlook calendar

Users with permission to send meeting bots can connect their Outlook calendar in **Account settings → Calendar**. The next hours of the calendar are then read every minute, and a bot is sent about a minute before each chosen meeting. Each user can choose all online meetings that they accepted or organize, only meetings that they organize, only accepted meetings organized inside the organization, or accepted meetings with a keyword. In every mode, a bot is sent to a meeting that someone else organizes only after the user has accepted the invitation, or has switched on the bot for that meeting. The permission, the storage quota, the transcription budget and the two concurrency limits are checked as for a bot sent by hand. The recording is added to the account of the calendar's owner. When the same meeting is chosen in the calendars of several users, one bot is sent for all of them (see [Several users in one meeting](#several-users-in-one-meeting)).

### App registration in Microsoft Entra ID

1. In the Entra admin center, open **App registrations → New registration**. Enter a name, for example *Speakr calendar*. Under supported account types, select **Accounts in this organizational directory only**.
2. Under **Redirect URI**, choose the platform **Web** and enter `<APP_BASE_URL>/calendar/microsoft/callback`, for example `https://speakr.example.com/calendar/microsoft/callback`.
3. Under **API permissions → Add a permission → Microsoft Graph → Delegated permissions**, add `Calendars.Read` and `offline_access`. If `User.Read` was added by default, remove this permission, which is not required. Then select **Grant admin consent** for the tenant. Without admin consent, each user is asked for consent.
4. Under **Certificates & secrets**, create a **New client secret**. Note the value and the expiry date of the secret. After the expiry, calendars are not read until a new secret is set.
5. Set the variables below and recreate the Speakr container.

| Variable | Value |
|---|---|
| `MS_CALENDAR_TENANT_ID` | Directory (tenant) ID, from the overview of the app |
| `MS_CALENDAR_CLIENT_ID` | Application (client) ID |
| `MS_CALENDAR_CLIENT_SECRET` | The client secret (or `MS_CALENDAR_CLIENT_SECRET_FILE`) |
| `MS_CALENDAR_REDIRECT_URI` | Required only when the registered address is not `<APP_BASE_URL>/calendar/microsoft/callback` |
| `MEETING_CALENDAR_SYNC_INTERVAL_SECONDS` | Seconds between two reads of the calendars, default 60 |
| `MEETING_CALENDAR_LOOKAHEAD_HOURS` | Hours read ahead and listed, default 12, at most 168 (a week); a higher value counts as 168. Every calendar is read for the whole time on each pass |
| `MEETING_CALENDAR_INTERNAL_DOMAINS` | Domains whose organizers count as internal, comma-separated; default the domain of each connected mailbox. A mailbox at a public mail service such as outlook.com or gmail.com has no internal domain by default |

The **Calendar** tab is shown to a user only when the tenant ID, client ID and client secret are set, meeting bots are set up, the user has the permission **Can record meetings with the bot**, and `meeting_calendar_enabled` is on.

| Setting | Variable | Default | Meaning |
|---|---|---|---|
| `meeting_calendar_enabled` | `MEETING_CALENDAR_ENABLED` | on | Whether users can connect their calendar. When the setting is off, calendars are not read and bots are not sent from them, but the connections are kept |
| `meeting_calendar_lead_seconds` | `MEETING_CALENDAR_LEAD_SECONDS` | 60 | Seconds before the start at which the bot is sent |

### Personal Microsoft accounts

The steps above are for work and school accounts of one organization. For personal accounts (outlook.com, hotmail.com, live.com), change the following:

| Accounts | Supported account types in step 1 | `MS_CALENDAR_TENANT_ID` |
|---|---|---|
| Personal accounts only | **Personal Microsoft accounts only** | `consumers` |
| Work, school and personal accounts | **Accounts in any organizational directory and personal Microsoft accounts** | `common` |

- An app can be registered only in a Microsoft Entra directory. For a personal account without a directory, a directory is created at the free sign-up for Azure.
- **Grant admin consent** does not apply to personal accounts. Each user is asked for consent when connecting a calendar.

### Sign-in, calendar reads and stored data

- Sign-in is the OAuth 2.0 authorization code flow with PKCE. The refresh token is stored encrypted, with a key derived from `SECRET_KEY`. After a change of `SECRET_KEY`, every user must connect again.
- When a token is no longer accepted by Microsoft (after revocation, a long pause or a password reset), **Connect again** is shown to the user and `calendar.reauth_required` is recorded in the audit log.
- The `calendarView` of the user's default calendar is read from Microsoft Graph, for the coming `MEETING_CALENDAR_LOOKAHEAD_HOURS`. The meeting link is taken from the online meeting of the event, or else from the location or the text. Only links to the platform hosts of meeting bots are accepted. Meeting links are not stored or logged. To recognize the same meeting and the same invitation in several calendars, keyed hashes of the meeting ID, the ID of the invitation and the address of the organizer are stored. The values cannot be read from the hashes.
- For the list of coming meetings, the title, the time, the organizer and the attendees of each meeting are stored. Attendees are stored by name, or by address when the name is missing, and rooms are left out. These details are visible only to the owner of the calendar. The details are removed a week after the meeting, and at once when the calendar is disconnected, the permission to record meetings is withdrawn or the account is deleted. They are not written to the log or the audit log.
- At most 500 events of a calendar are read in one pass, the earliest first. Meetings beyond this limit are not treated as removed, and are read in a later pass.
- One bot is sent per meeting. When the same meeting is chosen in the calendars of several users, the first calendar sends the bot. The others join the request when the same invitation is in both calendars, and receive the recording. Otherwise they ask for the recording (see [Several users in one meeting](#several-users-in-one-meeting)), and the list of meetings shows **Waiting for an answer**. For a moved meeting, the bot is sent at the new start. Bots are not sent to cancelled, declined or removed meetings. After a temporary refusal, for example because of the bot limits or an unavailable service, another attempt is made on every pass until 15 minutes after the start.
- When three bots in a row were not admitted to a series, the series is paused (`calendar.series_paused`) until the user resumes the series.
- Each bot is recorded in the audit log as `meeting_bot.created` with `origin` `calendar`, each joined request as `meeting_bot.joined`, and a bot that could not be sent as `meeting_bot.refused`.

## Troubleshooting

| What happens | Cause and remedy |
|---|---|
| **Test connection** fails | `MEETING_BOT_API_URL` is not reachable from inside the Speakr container, or the key is wrong. Vexa's API documentation at `<MEETING_BOT_API_URL>/docs` loads from inside the container when the address is right: `docker exec <speakr container> python -c "import urllib.request as u; print(u.urlopen('<MEETING_BOT_API_URL>/docs').status)"`. |
| A user sees no **Record a meeting** tab | `MEETING_BOT_PROVIDER` is empty, or the user does not have **Can record meetings with the bot**, or `MEETING_BOT_API_URL` is empty or was refused. In the last case the log has a line that begins with `MEETING_BOT_API_URL was refused:`. |
| "All meeting bots of this server are in use" | `meeting_bot_max_concurrent` is reached, or Vexa's `max_concurrent_bots` of the Speakr user is lower. |
| A user got no bot for a meeting | The audit log has a row `meeting_bot.refused` with the reason. When a limit is the reason, see [Number of bots](#number-of-bots). |
| A meeting is recorded by two bots | The users asked with the two kinds of Teams links (see [Several users in one meeting](#several-users-in-one-meeting)). |
| The bot stays at **Waiting to be admitted** | The meeting holds the bot in the lobby. Someone in the meeting admits it under its name. |
| The meeting view still shows **Joining** or **Waiting to be admitted** after the bot was admitted | The state is read from the service every `MEETING_BOT_POLL_INTERVAL_SECONDS` (default 30), so a change is shown up to that many seconds late. The recording is not affected: the audio and the start time are those of the service. For a shorter delay, lower the interval (5 at the least) or set up webhooks. See [Status updates](#status-updates-polling-and-webhooks). |
| **Not admitted to the meeting** | Nobody admitted the bot before the service gave up. |
| **Could not join the meeting** | The platform refused the bot before the lobby, as Google Meet often does (see above). |
| **Blocked by the meeting's policy** | The organiser's tenant or account does not allow guests or bots. |
| **Error of the meeting bot service** | The service failed. `docker logs vexa-lite` shows the cause with Vexa. |

## Privacy

- A meeting link can contain a passcode. Speakr keeps it only while the bot is active and deletes it when the bot ends. A keyed hash of the meeting ID stays for the seven days of the history list. The link is never written to the log, shown to administrators or sent in a webhook.
- The service's identifier of a bot is never shown or logged.
- A user who joins the request of another user, or asks for the recording, is not told who that is. The user who sent the bot and the owner of the recording see the names of the others, without email addresses.
- An ended bot stays in the user's history list for seven days and is then removed. The recording stays like any other recording.
- The audio also stays in the meeting-bot service's storage (with Vexa Lite, the volume `vexa-lite-storagedata`) until it is removed there.
- User webhooks receive `meeting_bot.started`, `meeting_bot.recording`, `meeting_bot.ended` and `meeting_bot.failed` (see [Webhooks](webhooks.md)); the audit log records bots that were sent, refused, left or failed, and requests that were joined, asked, accepted, declined or withdrawn (see [Audit log](audit-log.md)).
