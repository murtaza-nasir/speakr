<div align="center">
    <img src="static/img/icon-32x32.png" alt="Speakr Logo" width="32"/>
</div>

<h1 align="center">Speakr</h1>
<p align="center">Self-hosted AI transcription and intelligent note-taking platform</p>

<p align="center">
  <a href="https://www.gnu.org/licenses/agpl-3.0"><img alt="AGPL v3" src="https://img.shields.io/badge/License-AGPL_v3-blue.svg"></a>
  <a href="https://github.com/murtaza-nasir/speakr/actions/workflows/docker-publish.yml"><img alt="Docker Build" src="https://github.com/murtaza-nasir/speakr/actions/workflows/docker-publish.yml/badge.svg"></a>
  <a href="https://hub.docker.com/r/learnedmachine/speakr"><img alt="Docker Pulls" src="https://img.shields.io/docker/pulls/learnedmachine/speakr"></a>
  <a href="https://github.com/murtaza-nasir/speakr/releases/latest"><img alt="Latest Version" src="https://img.shields.io/badge/version-0.12.9-brightgreen.svg"></a>
</p>

<p align="center">
  <a href="https://murtaza-nasir.github.io/speakr">Documentation</a> •
  <a href="https://murtaza-nasir.github.io/speakr/getting-started">Quick Start</a> •
  <a href="https://murtaza-nasir.github.io/speakr/screenshots">Screenshots</a> •
  <a href="https://hub.docker.com/r/learnedmachine/speakr">Docker Hub</a> •
  <a href="https://github.com/murtaza-nasir/speakr/releases">Releases</a>
</p>

---

## Overview

Speakr transforms your audio recordings into organized, searchable, and intelligent notes. Built for privacy-conscious groups and individuals, it runs entirely on your own infrastructure, ensuring your sensitive conversations remain completely private.

<div align="center">
    <img src="docs/assets/images/screenshots/main-view.png" alt="Speakr Main Interface" width="750"/>
</div>

## Key Features

Speakr turns a recording into organized, searchable, shareable knowledge. Here is the pipeline:

### Capture
- **Flexible input** - record from your microphone, your computer's system or browser-tab audio, or both mixed together; or drag and drop existing files. A per-OS setup guide and a virtual-device picker surface Pulse / PipeWire monitors, BlackHole, VB-Cable, Voicemeeter, and Stereo Mix as inputs.
- **Long sessions** - in-app recordings stream to the server during capture, so sessions can run for hours and survive a page reload.
- **Hands-off intake** - a watched "black hole" folder auto-imports and processes any audio dropped into it, with optional per-user subfolders named by user id or username.

### Transcribe
- **Bring your own engine** - self-hosted WhisperX (recommended; it is what enables the speaker features below), OpenAI, Mistral / Voxtral, AssemblyAI, Tencent Cloud ASR, OpenASR, Alibaba FunASR, or any custom ASR webservice. The right connector is auto-detected from your configuration.
- **Speaker diarization** - automatic who-said-what labeling (WhisperX, or OpenAI's diarizing models).
- **Voice profiles** - recognize the same person across different recordings via voice embeddings, from the WhisperX ASR backend or, for other services that label speakers, from the included local speaker model.
- **Custom vocabulary and hotwords** (most effective with the WhisperX backend) - bias the transcriber toward names, jargon, and acronyms it would otherwise mishear; configurable globally, per tag / folder, or right in the upload and in-app recording dialogs, with reusable saved templates.
- **Automatic transcript corrections** - a name or term that is transcribed with the same wrong spelling in many recordings is replaced by a personal rule before the summary is written.
- **Synced playback** - click any line to jump to that moment, follow-along highlighting during playback, and a chat-style bubble view.
- **Language support** - automatic language detection plus the full Whisper language list (about one hundred languages), with names localized to your interface language.

### Understand
- **Summaries** - generated automatically, with prompts you can fully customize per recording, tag, or folder (including reusable prompt variables).
- **Event extraction** - surface action items and calendar-worthy events from a transcript.
- **Per-recording chat** - ask questions about a single recording in a floating, dockable panel; answers cite transcript timestamps as clickable chips that start playback at that moment.
- **Inquire Mode** - semantic search and natural-language chat across your entire library at once. An optional **agentic mode** (opt-in beta) upgrades this to an AI researcher that iteratively searches, lists, and reads your recordings until it can answer - showing every step live, and citing its sources with numbered links that open the recording and start playback at the cited segment. Ask "what did we decide about the pricing change, and did anyone disagree?" and it reads across the relevant meetings and cites each position back to where it was said. You decide what it may read: transcripts always, summaries and private notes only if you allow them.

### Organize
- **Folders and bulk operations** to keep a large library tidy.
- **Smart tags** with their own AI prompt and ASR settings - and stack, so multiple tags layer their instructions.
- **Retention policies** with auto-deletion and per-recording protection from cleanup.
- **Automated export** to templated files when a recording finishes.

### Collaborate
- **Multi-user** with **Single Sign-On** against any OIDC provider (Keycloak, Azure AD, Google, Auth0, Pocket ID).
- **Groups** with group-scoped tags that auto-share recordings to every member.
- **Granular internal sharing** (view / edit / reshare) and admin-controlled, secure **public links**.

### Automate
- **REST API v1** with a Swagger UI, for automation tools (n8n, Zapier, Make) and dashboards.
- **Signed webhooks** - HMAC-signed, SSRF-guarded, retrying outbound notifications on recording lifecycle events.
- **Usage budgets** for LLM tokens and transcription minutes, per user.
- **Audit log** for site admins - sign-ins, access to recordings, changes, shares and admin actions, with filters and export.

Speakr is also an installable Progressive Web App - mobile-first, with a phone share-target - and ships light/dark themes, an incognito mode, a configurable Help Center link for your own documentation, and a UI translated into seven languages.

An official native Android client, [Speakr for Android](https://github.com/murtaza-nasir/speakr-android), is also available for phones, foldables, and tablets, with background recording, offline caching, and feature parity with the web app.

## Works with Mailr

[Mailr](https://github.com/murtaza-nasir/mailr) is a self-hosted webmail application that I also develop. It includes a calendar, tasks, notes and an AI assistant, and mail accounts from any provider are connected over IMAP and SMTP. With a Speakr server connected, recordings are shown beside their meetings and emails, a follow-up email can be drafted from a recording, and its action items can be added as tasks. See [Speakr recordings](https://murtaza-nasir.github.io/mailr/user-guide/recordings/) in the Mailr documentation.

## Unofficial Companion Apps

These apps were built by members of the community for use with your own Speakr server. They are maintained by their authors, not by this project, and I have not tested them myself.

| App | Platform | Description |
|---|---|---|
| [Minutes for Speakr](https://github.com/Inrego/SpeakrApp) | Android, Windows | Recording on the device with upload to Speakr, including automatic recording and automatic folder uploads |
| [MeetingRecorder](https://github.com/Feridoun/MeetingRecorder) | Windows | Tray app for recording both sides of a call, with upload to Speakr through an API token |
| [Mimio](https://github.com/i-iooi-i/Mimio) | Windows | Desktop client based on Minutes for Speakr, with a floating recorder and an English and Simplified Chinese interface |
| [speakr-mcp](https://github.com/jjsmackay/speakr-mcp) | MCP server | Search, reading and Inquire questions over your recordings for AI assistants such as Claude Code and Claude Desktop, with an API token |

See [Companion Apps](https://murtaza-nasir.github.io/speakr/user-guide/companion-apps) in the documentation.

## Real-World Use Cases

Different people use Speakr's collaboration and retention features in different ways:

| Use Case | Setup | What It Does |
|----------|-------|-------------|
| **Family memories** | Create "Family" group with protected tag | Everyone gets access to trips and events automatically, recordings preserved forever |
| **Book club discussions** | "Book Club" group, tag monthly meetings | All members auto-share discussions, can add personal notes about what resonated |
| **Work project group** | Share individually with 3 teammates | Temporary collaboration, easy to revoke when project ends |
| **Daily group standups** | Group tag with 14-day retention | Auto-share with group, auto-cleanup of routine meetings |
| **Architecture decisions** | Engineering group tag, protected from deletion | Technical discussions automatically shared, preserved permanently as reference |
| **Client consultations** | Individual share with view-only permission | Controlled external access, clients can't accidentally edit |
| **Research interviews** | Protected tag + Obsidian export | Preserve recordings indefinitely, transcripts auto-import to note-taking system |
| **Legal consultations** | Group tag with 7-year retention | Automatic sharing with legal group, compliance-based retention |
| **Sales calls** | Group tag with 1-year retention | Whole sales group learns from each call, cleanup after sales cycle |

### Creative Tag Prompt Examples

Tags with custom prompts transform raw recordings into exactly what you need:

- **Recipe recordings**: Record yourself cooking while narrating - tag with "Recipe" to convert messy speech into formatted recipes with ingredient lists and numbered steps
- **Lecture notes**: Students tag lectures with "Study Notes" to get organized outlines with concepts, examples, and definitions instead of raw transcripts
- **Code reviews**: "Code Review" tag extracts issues, suggested changes, and action items in technical language developers can use directly
- **Meeting summaries**: "Action Items" tag ignores discussion and returns just decisions, tasks, and deadlines

### Tag Stacking for Combined Effects

Stack multiple tags to layer instructions:
- "Recipe" + "Gluten Free" = Formatted recipe with gluten substitution suggestions
- "Lecture" + "Biology 301" = Study notes format focused on biological terminology
- "Client Meeting" + "Legal Review" = Client requirements plus legal implications highlighted

The order can matter - start with format tags, then add focus tags for best results.

### Integration Examples

- **Obsidian/Logseq**: Enable auto-export to write completed transcripts directly to your vault using your custom template - no manual export needed
- **Documentation wikis**: Map auto-export to your wiki's import folder for seamless transcript publishing
- **Content creation**: Create SRT subtitle templates from your audio recordings for podcasts or video content
- **Project management**: Extract action items with custom tag prompts, then auto-export for automated task creation

## Quick Start

### Using Docker (Recommended)

You need Docker Engine 20.10 or later and Docker Compose 2.0 or later, on a linux/amd64 or linux/arm64 host, with at least 4GB of RAM (8GB recommended), about 20GB of free disk space, and TCP port 8899 free on the host. The commands below use `wget`; where it is not installed (for example on a stock macOS install), download the same URLs with `curl -o <file> <url>` instead. The [Installation Guide](https://murtaza-nasir.github.io/speakr/getting-started/installation) lists the full production requirements.

```bash
# Create project directory
mkdir speakr && cd speakr

# Download docker-compose configuration:
wget https://raw.githubusercontent.com/murtaza-nasir/speakr/master/config/docker-compose.example.yml -O docker-compose.yml

# Download the environment template:
wget https://raw.githubusercontent.com/murtaza-nasir/speakr/master/config/env.example -O .env

# Configure your API keys and launch
nano .env
docker compose up -d

# Access at http://localhost:8899
```

> **Lightweight image:** Use `learnedmachine/speakr:lite` for a smaller image (~725MB vs ~4.4GB) that skips PyTorch. All features work normally. Inquire Mode uses basic text search unless you set `EMBEDDING_BASE_URL` to an OpenAI-compatible embedding provider.

**Required API Keys:**
- `TRANSCRIPTION_API_KEY` - For speech-to-text (OpenAI) or `ASR_BASE_URL` for self-hosted
- `TEXT_MODEL_API_KEY` - For summaries, titles, and chat (OpenRouter or OpenAI; not needed for a local server without authentication)

### Transcription Options

Speakr uses a **connector-based architecture** that auto-detects your transcription provider:

| Option | Setup | Speaker Diarization | Voice Profiles |
|--------|-------|---------------------|----------------|
| **OpenAI Transcribe** | API key | Yes (`gpt-4o-transcribe-diarize`) | No |
| **WhisperX ASR** | GPU container | Yes (best quality) | Yes |
| **Mistral Voxtral** | API key | Yes (built-in) | No |
| **VibeVoice ASR** | Self-hosted (vLLM) | Yes (built-in) | No |
| **MOSI/Mossland MOSS** | Hosted API key | Yes (built-in) | No |
| **AssemblyAI** | API key | Yes (built-in) | No |
| **Tencent Cloud ASR** | API keys (+ S3/COS bucket for files over 5 MiB) | Yes (built-in) | No |
| **OpenASR** | Self-hosted server | Yes (built-in) | No |
| **Alibaba FunASR** | API key + OSS bucket | Yes (built-in) | No |
| **Legacy Whisper** | API key | No | No |

For a service with speaker diarization and "No" under Voice Profiles, voice embeddings can be computed on the Speakr server with the included local speaker model. The setting `local_speaker_embeddings` in **Admin > System settings** is off by default. See the [model configuration guide](https://murtaza-nasir.github.io/speakr/admin-guide/model-configuration#optional-local-speaker-embeddings).

**Simplest setup (OpenAI with diarization):**
```bash
TRANSCRIPTION_API_KEY=sk-your-openai-key
TRANSCRIPTION_MODEL=gpt-4o-transcribe-diarize
```

**Best quality (Self-hosted WhisperX):**
```bash
ASR_BASE_URL=http://whisperx-asr:9000
ASR_RETURN_SPEAKER_EMBEDDINGS=true  # Enable voice profiles
```
Requires [WhisperX ASR Service](https://github.com/murtaza-nasir/whisperx-asr-service) container with GPU.

**Mistral Voxtral (cloud diarization):**
```bash
TRANSCRIPTION_CONNECTOR=mistral
TRANSCRIPTION_API_KEY=your-mistral-key
TRANSCRIPTION_MODEL=voxtral-mini-latest
```

**VibeVoice ASR (self-hosted, no cloud dependency):**
```bash
TRANSCRIPTION_CONNECTOR=vibevoice
TRANSCRIPTION_BASE_URL=http://your-vllm-server:8000
TRANSCRIPTION_MODEL=vibevoice
```
Requires [VibeVoice](https://huggingface.co/microsoft/VibeVoice-ASR) served via vLLM with GPU.

**MOSI/Mossland MOSS (hosted multi-speaker transcription):**
```bash
TRANSCRIPTION_CONNECTOR=mossland
TRANSCRIPTION_API_KEY=your-mosi-api-key
TRANSCRIPTION_MODEL=moss-transcribe-diarize
```
Create a key in the [MOSI API Key console](https://studio.mosi.cn/app/api-keys). The connector keeps long recordings in one provider task so speaker labels remain consistent, and it resumes stalled SSE jobs through task polling without submitting a duplicate. This connector uploads recordings to the third-party MOSI/Mossland service at `api.mosi.cn`; audio is not processed entirely on your self-hosted Speakr instance.

**AssemblyAI (cloud diarization, long multi-speaker meetings):**
```bash
TRANSCRIPTION_CONNECTOR=assemblyai
TRANSCRIPTION_API_KEY=your-assemblyai-key
```
Handles multi-hour, multi-speaker files in a single job. New accounts get free credits with no card required.

**Tencent Cloud ASR (Chinese and English meetings):**
```bash
TRANSCRIPTION_CONNECTOR=tencent_asr
TENCENT_SECRET_ID=your-secret-id
TENCENT_SECRET_KEY=your-secret-key
```
Files over 5 MiB are passed to Tencent through an S3-compatible bucket such as Tencent COS. See the [Tencent ASR guide](https://murtaza-nasir.github.io/speakr/advanced/tencent-asr) for engines and storage.

> **PyTorch 2.6 Users:** If you encounter a "Weights only load failed" error with WhisperX, add `TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=true` to your ASR container. See [troubleshooting](https://murtaza-nasir.github.io/speakr/troubleshooting#pytorch-26-weights-loading-error-whisperx-asr-service) for details.

**[View Full Installation Guide →](https://murtaza-nasir.github.io/speakr/getting-started/installation)**

## Documentation

Complete documentation is available at **[murtaza-nasir.github.io/speakr](https://murtaza-nasir.github.io/speakr)**

- [Getting Started](https://murtaza-nasir.github.io/speakr/getting-started) - Quick setup guide
- [User Guide](https://murtaza-nasir.github.io/speakr/user-guide/) - Learn all features
- [Admin Guide](https://murtaza-nasir.github.io/speakr/admin-guide/) - Administration and configuration
- [Troubleshooting](https://murtaza-nasir.github.io/speakr/troubleshooting) - Common issues and solutions
- [FAQ](https://murtaza-nasir.github.io/speakr/faq) - Frequently asked questions

## Latest Release (v0.12.9)

- Security: a merge in which the originals are deleted is accepted from a scoped API token only with the `delete` scope. While usernames are hidden, a recipient who may share a recording onward is no longer given the usernames of the owner and of the other recipients. A meeting bot webhook with a body over 256 KiB is refused.
- Fixed: a value of the wrong type in a native sign-in or templates API request is answered with 400, and the path of the migration script in `scripts/migrate_docker.sh` is corrected.
- Faster: fewer database queries are made for the System statistics tab, the recording page, the processing queue panel, and keyword and semantic search, and an uploaded file is inspected with fewer ffprobe runs.
- Processing jobs: a job that follows another job, such as the summary after a transcription, is started without the wait of up to one second.

### v0.12.8

- SSO group rules: access and the administrator role can be decided by the groups of the identity provider, with `SSO_ALLOWED_GROUPS`, `SSO_ADMIN_GROUPS`, `SSO_GROUPS_CLAIM` and `SSO_SCOPES`. The settings for Microsoft Entra ID, Keycloak, Authentik and Authelia are in the [SSO guide](https://murtaza-nasir.github.io/speakr/admin-guide/sso-setup/#access-and-administrators-from-groups).
- Attachment extensions: an administrator can limit the extensions of attached files in Admin > System settings (`allowed_attachment_extensions`).
- Fixed on SQLite: a saved speaker, tag, group or username with a capital letter outside ASCII, such as "Иван" or "Élodie", is found by its name again. Duplicate speakers from earlier versions can be merged with `scripts/merge_duplicate_speakers.py`; see [troubleshooting](https://murtaza-nasir.github.io/speakr/troubleshooting/).
- Fixed: the admin dashboard in Safari on iPhone, the advice for a "File too large" error, and repeated uploads to the transcription service after a 504 answer.
- Merge: at most 20 recordings can be merged at once, deleting the originals is offered only to users who may delete recordings, and the storage quota is checked.
- Security: the session is renewed at sign-in, native SSO sign-in and attachment handling are checked more strictly, a tag or folder filter is applied only for tags and folders that the user can see, and the addresses of the meeting bot service are validated.

### v0.12.7

- API v1 user preferences: `GET /api/v1/users/me` now returns saved AI prompt, language, calendar extraction, and summary-notes preferences (`summary_prompt`, `title_prompt`, `transcription_language`, `output_language`, `extract_events`, `summary_include_notes`) so native mobile clients load your existing account settings accurately.
- API v1 tag parity: `GET / POST / PUT /api/v1/tags` now persist and return full tag processing, retention, and watch-folder fields (`default_transcription_model`, `default_hotwords`, `default_initial_prompt`, `retention_days`, `protect_from_deletion`, `is_auto_process`) matching Speakr Web.
- Capability discovery: `GET /api/v1/capabilities` now reports `auto_export` and `auto_processing` feature flags so clients only display export templates and watch-folder tag controls when enabled on the server.

### v0.12.6

- Official Android app support: [Speakr for Android](https://github.com/murtaza-nasir/speakr-android) connects directly to your self-hosted Speakr server on phones, foldables and tablets. API v1 now exposes the full set of endpoints needed by native mobile clients, including attachments, internal sharing, notifications, processing jobs, templates, API tokens, speaker voice suggestions, recording merges, usage summaries and Inquire sessions.
- Native mobile SSO: server-mediated PKCE sign-in works out of the box for native clients whenever SSO is enabled on Speakr, through `/api/v1/auth/native-config` and `/api/v1/auth/sso/exchange`. Deployments that prefer direct OIDC sign-in from the client can configure `SSO_NATIVE_CLIENT_ID` (and `SSO_NATIVE_SERVER_FLOW`) in `.env`.
- Database and API performance: added 15 missing indexes on foreign keys across recordings, events, shares, speakers, folders, tags, tokens and templates (`0016_hot_foreign_key_indexes`). The startup check for unindexed Inquire recordings now uses a single SQL anti-join instead of scanning every recording row. Listing recordings, reading the changes feed, searching and fetching `/api/v1/stats` avoid loading full transcript, summary and embedding columns when they are not needed, and bulk recording, tag and speaker operations now batch their database queries.
- Web app responsiveness: startup fetches no longer wait on initial-prompt templates before loading the library, background polling for notifications, reprocessing, the job queue, admin jobs and summary follow-ups pauses while the browser tab is hidden and refreshes when the tab returns to the foreground, and redundant reactive watchers were removed.


[Full release notes](https://github.com/murtaza-nasir/speakr/releases/tag/v0.12.9) · [All releases](https://github.com/murtaza-nasir/speakr/releases)

## Screenshots

<table align="center" border="0">
  <tr>
    <td align="center">
      <img src="docs/assets/images/screenshots/main-view-chat-notes.png" alt="Main view with chat and notes" width="400"/>
      <br><em>Main view with floating chat and notes</em>
    </td>
    <td align="center">
      <img src="docs/assets/images/screenshots/main-view-video.png" alt="Video playback" width="400"/>
      <br><em>Video playback synced to the transcript</em>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="docs/assets/images/screenshots/inquire-semantic-search.png" alt="Semantic search" width="400"/>
      <br><em>Ask questions across all your recordings</em>
    </td>
    <td align="center">
      <img src="docs/assets/images/screenshots/main-view-stats.png" alt="Recording stats" width="400"/>
      <br><em>Per-recording stats and speaker breakdown</em>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="docs/assets/images/screenshots/mobile-summary.png" alt="Mobile summary" width="220"/>
      <br><em>On mobile: summary with bottom navigation</em>
    </td>
    <td align="center">
      <img src="docs/assets/images/screenshots/mobile-transcript.png" alt="Mobile transcript" width="220"/>
      <br><em>On mobile: transcript with speaker names</em>
    </td>
  </tr>
</table>

**[View Full Screenshot Gallery →](https://murtaza-nasir.github.io/speakr/screenshots)**

## Technology Stack

- **Backend**: Python/Flask with SQLAlchemy
- **Frontend**: Vue.js 3 with Tailwind CSS
- **AI/ML**: OpenAI Whisper, OpenRouter, Ollama support
- **Database**: SQLite (default) or PostgreSQL
- **Deployment**: Docker, Docker Compose

## Reporting Issues

- [Report bugs](https://github.com/murtaza-nasir/speakr/issues)
- [Request features](https://github.com/murtaza-nasir/speakr/discussions)

## License

This project is **dual-licensed**:

1.  **GNU Affero General Public License v3.0 (AGPLv3)**
    [![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](https://www.gnu.org/licenses/agpl-3.0)

    Speakr is offered under the AGPLv3 as its open-source license. You are free to use, modify, and distribute this software under the terms of the AGPLv3. A key condition of the AGPLv3 is that if you run a modified version on a network server and provide access to it for others, you must also make the source code of your modified version available to those users under the AGPLv3.

    * You **must** create a file named `LICENSE` (or `COPYING`) in the root of your repository and paste the full text of the [GNU AGPLv3 license](https://www.gnu.org/licenses/agpl-3.0.txt) into it.
    * Read the full license text carefully to understand your rights and obligations.

2.  **Commercial License**

    For users or organizations who cannot or do not wish to comply with the terms of the AGPLv3 (for example, if you want to integrate Speakr into a proprietary commercial product or service without being obligated to share your modifications under AGPLv3), a separate commercial license is available.

    Please contact **speakr maintainers** for details on obtaining a commercial license.

**You must choose one of these licenses** under which to use, modify, or distribute this software. If you are using or distributing the software without a commercial license agreement, you must adhere to the terms of the AGPLv3.

Third-party components and their licenses are listed in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

## Contributing

We welcome contributions to Speakr! There are many ways to help:

- **Bug Reports & Feature Requests**: [Open an issue](https://github.com/murtaza-nasir/speakr/issues)
- **Discussions**: [Share ideas and ask questions](https://github.com/murtaza-nasir/speakr/discussions)
- **Documentation**: Help improve our docs
- **Translations**: Contribute translations for internationalization

### Code Contributions

By submitting a pull request, you agree to our [Contributor License Agreement (CLA)](CLA.md). This ensures we can maintain our dual-license model (AGPLv3 and Commercial). You retain copyright ownership of your contribution — the CLA simply grants us permission to include it in both the open source and commercial versions of Speakr. Our bot will post a reminder when you open a PR.

**See our [Contributing Guide](CONTRIBUTING.md) for complete details on:**
- How the CLA works and why we need it
- Step-by-step contribution process
- Development setup instructions
- Coding standards and best practices
