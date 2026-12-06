# Meeting bots

A meeting bot joins a Teams, Zoom, Google Meet or Webex meeting under a visible name, records the audio and leaves. The audio becomes a new recording of the user who sent the bot and goes through the normal transcription and summary path, with the meeting date and the platform filled in.

Speakr does not run the bot itself. Joining a meeting needs a headless browser or a platform SDK for each meeting, up to 4 CPU cores and 4 GiB of memory per bot, and the platforms change their web clients often. Speakr therefore connects to a self-hosted meeting-bot service that the administrator runs, in the same way as it connects to a transcription service. Two services are supported:

| | Vexa | Attendee |
|---|---|---|
| Source | [github.com/Vexa-ai/vexa](https://github.com/Vexa-ai/vexa) | [github.com/attendee-labs/attendee](https://github.com/attendee-labs/attendee) |
| License | Apache-2.0 | Elastic-2.0 (source available; no hosting for third parties) |
| Platforms | Google Meet, Teams, Zoom (web client) | Zoom (official SDK), Google Meet, Teams, Webex |
| Chat notice on join | Google Meet only | All platforms |
| Bot picture | No (camera off) | Yes |
| Deployment | Docker Compose, one container per bot | Django, PostgreSQL, Redis and an S3-compatible store; Kubernetes for concurrent bots |

Vexa is the simpler choice for a single server. Attendee is the choice for Zoom through the official SDK and for Webex.

## Recording law and meeting policies

Recording laws and the policies of the meeting's organiser apply to every recording a bot makes. Many jurisdictions require the consent of every participant. The bot joins under a name that always contains a word such as "recorder", and where the service supports it, the bot posts a chat notice on joining: "Speakr is recording this meeting for <user name>."

A bot can be held in the lobby or refused:

- **Teams.** A bot joins as a browser guest (with Attendee, optionally as a signed-in Microsoft 365 account). Tenants can block guests, and since November 2026 the default `ExternalBotAccessMode` policy holds detected bots in the lobby until someone admits them. A bot registered through the user's own Entra app is not supported: that route needs a Graph media bot on Windows Server in Azure, which neither service offers.
- **Zoom.** Since 2 March 2026 a bot built on the Zoom Meeting SDK needs an OBF or ZAK token to join meetings outside its own account (Attendee). A web-client bot (Vexa) joins as a guest and can be held in the waiting room.
- **Google Meet.** A bot joins as a guest and must be admitted unless the meeting lets anyone with the link join. The Google Meet Media API, which some services use, ends on 15 January 2027; neither supported service depends on it.
- **Webex.** Attendee only.

## Setup

### 1. Run the meeting-bot service

**Vexa.** Vexa ships a Docker Compose stack. Use the compose file and the `.env` template of the Vexa release you deploy; the outline below shows only the parts Speakr relies on.

```yaml
services:
  vexa-gateway:          # the API that Speakr calls, port 8056 inside the network
    image: <the API gateway image of the Vexa release>
    env_file: .env       # includes the admin token and the database settings
    networks: [speakr]
  vexa-bot-manager:      # starts one bot container per meeting
    image: <the bot manager image of the Vexa release>
    env_file: .env
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
    networks: [speakr]
  # plus the database, Redis and the recording store of the Vexa release

networks:
  speakr:
    external: true       # the network of the Speakr container
```

Create a Vexa user and an API key for Speakr with Vexa's admin API, and set `RECORDING_ENABLED=true`. Speakr turns Vexa's own transcription off for every bot. Vexa refuses webhook addresses on private networks for its users; on a private network, set Vexa's system webhook (`VEXA_SYSTEM_WEBHOOK_URL`, `VEXA_SYSTEM_WEBHOOK_SECRET`, `VEXA_SYSTEM_WEBHOOK_ALLOW_PRIVATE_HTTP=true`) to the Speakr address below, or rely on polling alone.

**Attendee.** Follow Attendee's own deployment guide in the `docs/` folder of [its repository](https://github.com/attendee-labs/attendee). Create a project and an API key, and copy the project's webhook secret from **Settings → Webhooks**. Speakr asks for audio only (MP3) and turns Attendee's transcription off for every bot.

### 2. Configure Speakr

Set these in `.env` and restart Speakr:

| Variable | Value |
|---|---|
| `MEETING_BOT_PROVIDER` | `vexa` or `attendee`; empty turns meeting bots off |
| `MEETING_BOT_API_URL` | The service's API address as Speakr reaches it, for example `http://vexa-gateway:8056` or `http://attendee:8000` |
| `MEETING_BOT_API_KEY` | The API key of the service |
| `MEETING_BOT_WEBHOOK_SECRET` | The secret that signs the service's webhooks (optional) |
| `MEETING_BOT_POLL_INTERVAL_SECONDS` | Seconds between two polls, default 30 |

The webhook address is `<APP_BASE_URL>/api/meeting-bots/webhook/<provider>`, for example `https://speakr.example.com/api/meeting-bots/webhook/vexa`. With Attendee, Speakr passes this address with each bot when `APP_BASE_URL` and the webhook secret are both set. A webhook whose signature does not match the secret is refused. Without webhooks, Speakr polls every bot that has not ended, so a service that cannot reach Speakr still works, with up to one poll interval of delay.

**Admin → System Settings** has these settings, which apply without a restart:

| Setting | Default | Meaning |
|---|---|---|
| `meeting_bot_max_minutes` | 180 | The bot leaves after this many minutes; the audio up to then is kept |
| `meeting_bot_max_concurrent` | 2 | Bots in meetings at the same time on this instance |
| `meeting_bot_max_per_user` | 1 | Bots in meetings at the same time for one user |
| `meeting_bot_default_name` | Speakr recorder | The bot's name when the user set none |
| `meeting_bot_image` | on | Whether the bot shows the Speakr picture as its camera image (Attendee) |

Each bot uses server resources and records other people, so the permission is per user and off by default. Turn on **Meeting bot** for a user in **User management**. The **Test connection** button makes a read-only call to the service.

## What users see

A user with the permission opens **New recording → Record a meeting**, pastes the link and sees the detected platform, the bot name and the chat notice. Speakr accepts only links to Teams, Zoom, Google Meet and Webex hosts. The bot name must contain a word that marks it as a recorder, such as "recorder", "recording" or "notetaker", or the same word in another interface language. Teams accepts only letters, digits, spaces and `- ' . _ @` in a name.

The storage quota, the monthly transcription budget and the two limits above are checked before the bot is sent. While the bot is active, a meeting card in the processing queue shows its state: Joining, Waiting to be admitted, Recording, Leaving, Processing, Done or Failed. A failure names its reason: not admitted, removed, link invalid, blocked by the meeting's policy, or service error. The **Leave** button makes the bot leave at once; the audio up to then is kept.

When the service has the audio ready, Speakr downloads it at once with a `meeting_bot_fetch` job in the Conversion and trim queue (the Jobs tab shows active bots on the **Meeting bots** line of that queue). The recording is titled with the title the user typed, or `<Platform> meeting <date time>` until the title step names it, and gets the meeting date, tags and folder chosen in the form.

## Privacy

- A meeting link can contain a passcode. Speakr keeps it only while the bot is active and deletes it when the bot ends. It is never written to the log, shown to administrators or sent in a webhook.
- The service's identifier of a bot is never shown or logged.
- An ended bot stays in the user's history list for seven days and is then removed. The recording stays like any other recording.
- User webhooks receive `meeting_bot.started`, `meeting_bot.recording`, `meeting_bot.ended` and `meeting_bot.failed` (see [Webhooks](webhooks.md)); the audit log records `meeting_bot.created`, `meeting_bot.left` and `meeting_bot.failed` (see [Audit log](audit-log.md)).
