<div align="center">
    <img src="static/img/icon-32x32.png" alt="Speakr Logo" width="32"/>
</div>

<h1 align="center">Speakr</h1>
<p align="center">Self-hosted AI transcription and intelligent note-taking platform</p>

<p align="center">
  <a href="https://www.gnu.org/licenses/agpl-3.0"><img alt="AGPL v3" src="https://img.shields.io/badge/License-AGPL_v3-blue.svg"></a>
  <a href="https://github.com/murtaza-nasir/speakr/actions/workflows/docker-publish.yml"><img alt="Docker Build" src="https://github.com/murtaza-nasir/speakr/actions/workflows/docker-publish.yml/badge.svg"></a>
  <a href="https://hub.docker.com/r/learnedmachine/speakr"><img alt="Docker Pulls" src="https://img.shields.io/docker/pulls/learnedmachine/speakr"></a>
  <a href="https://github.com/murtaza-nasir/speakr/releases/latest"><img alt="Latest Version" src="https://img.shields.io/badge/version-0.12.15-brightgreen.svg"></a>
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

Speakr transforms your audio recordings into organized, searchable, and intelligent notes. Built for privacy-conscious groups and individuals, it runs on your own infrastructure, so your recordings remain under your control.

<div align="center">
    <img src="docs/assets/images/screenshots/main-view.png" alt="Speakr Main Interface" width="750"/>
</div>

## Key Features

Speakr turns a recording into organized, searchable, shareable knowledge. Here is the pipeline:

### Capture
- **Flexible input** - record from your microphone, your computer's system or browser-tab audio, or both mixed together; or drag and drop existing files. A per-OS setup guide and a virtual-device picker surface Pulse / PipeWire monitors, BlackHole, VB-Cable, Voicemeeter, and Stereo Mix as inputs.
- **Long sessions** - in-app recordings stream to the server during capture, so sessions can run for hours and survive a page reload.
- **Hands-off intake** - a watched black hole directory auto-imports and processes any audio dropped into it, with optional per-user subfolders named by user id or username.

### Transcribe
- **Bring your own engine** - self-hosted WhisperX (recommended; it is what enables the speaker features below), OpenAI, Azure OpenAI, Mistral / Voxtral, AssemblyAI, Tencent Cloud ASR, Mossland, OpenASR, Alibaba FunASR, VibeVoice, or any OpenAI-compatible ASR webservice. The right connector is auto-detected from your configuration.
- **Speaker diarization** - automatic who-said-what labeling, with the connectors that return speaker labels (see the table under Quick Start).
- **Voice profiles** - recognize the same person across different recordings via voice embeddings, from the WhisperX ASR backend or, for other services that label speakers, from the included local speaker model.
- **Custom vocabulary and hotwords** (most effective with the WhisperX backend) - bias the transcriber toward names, jargon, and acronyms it would otherwise mishear; configurable globally, per tag / folder, or right in the upload and in-app recording dialogs, with reusable saved templates.
- **Automatic transcript corrections** - a name or term that is transcribed with the same wrong spelling in many recordings is replaced by a personal rule before the summary is written.
- **Synced playback** - click any line to jump to that moment, follow-along highlighting during playback, and a chat-style bubble view.
- **Language support** - automatic language detection plus the full Whisper language list (about one hundred languages), with names localized to your interface language.

### Understand
- **Summaries** - generated automatically, with prompts you can fully customize per recording, tag, or folder (including reusable prompt variables).
- **Event extraction** - surface action items and calendar-worthy events from a transcript.
- **Chat with Ambrose** - ask questions about a single recording in a floating, dockable panel; answers cite transcript timestamps as clickable chips that start playback at that moment.
- **Ask Ambrose** - semantic search and natural-language chat across your entire library at once. An optional **agentic mode** (opt-in beta) upgrades this to an AI researcher that iteratively searches, lists, and reads your recordings until it can answer - showing every step live, and citing its sources with numbered links that open the recording and start playback at the cited segment. Ask "what did we decide about the pricing change, and did anyone disagree?" and it reads across the relevant meetings and cites each position back to where it was said. You decide what it may read: transcripts always, summaries and private notes only if you allow them.

### Organize
- **Folders with subfolders and bulk operations** to keep a large library tidy.
- **Smart tags** with their own AI prompt and ASR settings - and stack, so multiple tags layer their instructions.
- **Retention policies** with auto-deletion and per-recording protection from cleanup.
- **Automated export** to templated files when a recording finishes.

### Collaborate
- **Multi-user** with **Single Sign-On** against any OIDC provider (Keycloak, Azure AD, Google, Auth0, Pocket ID).
- **Groups** with group-scoped tags that auto-share recordings to every member.
- **Granular internal sharing** (view / edit / reshare) and admin-controlled, secure **share links**.

### Automate
- **REST API v1** with a Swagger UI, for automation tools (n8n, Zapier, Make) and dashboards.
- **Signed webhooks** - HMAC-signed, SSRF-guarded, retrying outbound notifications on recording lifecycle events.
- **Usage budgets** for LLM tokens and transcription minutes, per user.
- **Audit log** for site admins - sign-ins, access to recordings, changes, shares and admin actions, with filters and export.

Speakr is also an installable Progressive Web App - mobile-first, with a phone share-target - and ships six interface themes, an incognito mode, a configurable Help Center link for your own documentation, and a UI translated into eight languages.

An official native Android client, [Speakr for Android](https://github.com/murtaza-nasir/speakr-android), is also available for phones, foldables, and tablets, with background recording and offline caching.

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
mkdir -p uploads instance

# Download docker-compose configuration:
wget https://raw.githubusercontent.com/murtaza-nasir/speakr/master/config/docker-compose.example.yml -O docker-compose.yml

# Download the environment template:
wget https://raw.githubusercontent.com/murtaza-nasir/speakr/master/config/env.example -O .env

# Configure your API keys and set ADMIN_PASSWORD, then launch. The first
# admin account is created from ADMIN_USERNAME, ADMIN_EMAIL and
# ADMIN_PASSWORD on the first start; the template disables registration,
# so nobody can sign in while ADMIN_PASSWORD is empty.
nano .env
docker compose up -d

# Access at http://localhost:8899
```

> **Lightweight image:** Use `learnedmachine/speakr:lite` for a smaller image (~725MB vs ~4.4GB) that skips PyTorch. All features work normally. Ask Ambrose uses basic text search unless you set `EMBEDDING_BASE_URL` to an OpenAI-compatible embedding provider.

**Required API Keys:**
- `TRANSCRIPTION_API_KEY` - For speech-to-text (OpenAI) or `ASR_BASE_URL` for self-hosted
- `TEXT_MODEL_API_KEY` - For summaries, titles, and chat (OpenRouter or OpenAI; not needed for a local server without authentication)

A self-hosted ASR endpoint needs no transcription API key, and a transcription service can also be configured later in Admin > System settings > Transcription models; until a default model exists, recordings fail with a configuration message.

### Transcription Options

Speakr uses a **connector-based architecture** that auto-detects your transcription provider:

| Option | Setup | Speaker Diarization | Voice Profiles |
|--------|-------|---------------------|----------------|
| **OpenAI Transcribe** | API key | Yes (`gpt-4o-transcribe-diarize`) | No |
| **Azure OpenAI Transcribe** | API key + endpoint/deployment | Yes, with a diarizing deployment | No |
| **WhisperX ASR** | GPU container | Yes (best quality) | Yes |
| **Mistral Voxtral** | API key | Yes (built-in) | No |
| **VibeVoice ASR** | Self-hosted (vLLM) | Yes (built-in) | No |
| **audio.cpp** | Self-hosted server | Depends on the model | No |
| **MOSI/Mossland MOSS** | Hosted API key | Yes (built-in) | No |
| **AssemblyAI** | API key | Yes (built-in) | No |
| **Tencent Cloud ASR** | API keys (+ S3/COS bucket for files over 5 MiB) | Yes (built-in) | No |
| **OpenASR** | Self-hosted server | Yes (built-in) | Yes, when enabled for the server |
| **Alibaba FunASR** | API key + OSS bucket | Yes (built-in) | No |
| **Legacy Whisper** | API key | No | No |

For a service with speaker diarization and "No" under Voice Profiles, voice embeddings can be computed on the Speakr server with the included local speaker model. The setting `local_speaker_embeddings` in **Admin > System settings** is off by default. See the [model configuration guide](https://murtaza-nasir.github.io/speakr/admin-guide/model-configuration#optional-local-speaker-embeddings).

**Simplest setup (OpenAI with diarization):**
```bash
TRANSCRIPTION_API_KEY=sk-your-openai-key
TRANSCRIPTION_MODEL=gpt-4o-transcribe-diarize
```

> **Note:** OpenAI shuts down `gpt-4o-transcribe-diarize` (and `whisper-1`, `gpt-4o-transcribe` and `gpt-4o-mini-transcribe`) on 26 February 2027. `gpt-transcribe` replaces them but does not identify speakers.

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
Create a key in the MOSI API console. The connector keeps long recordings in one provider task so speaker labels remain consistent, and it resumes stalled SSE jobs through task polling without submitting a duplicate. This connector uploads recordings to the third-party MOSI/Mossland service at `api.mosi.cn`; audio is not processed entirely on your self-hosted Speakr instance.

**AssemblyAI (cloud diarization, long multi-speaker meetings):**
```bash
TRANSCRIPTION_CONNECTOR=assemblyai
TRANSCRIPTION_API_KEY=your-assemblyai-key
```
Handles multi-hour, multi-speaker files in a single job.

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

## Latest Release (v0.12.15)

- Meeting bots: when several users ask for a bot in the same meeting, one bot is sent. The recording can be shared with these users, or each user receives a separate recording.
- Administrators see a warning when more bots are needed for the coming calendar meetings than the limits allow.
- Sharing: owners can turn off editing and re-sharing for every share of their recordings, or revoke the share. Only the owner of a recording can trim it.
- New option in the account settings to sign out of all browsers. Administrators can set the default or turn the option on for all accounts.
- An API key can be entered for a WhisperX service (0.5.3 or later).
- The Docker image is smaller. `bash`, `apt` and `pip` are no longer included.
- Fixed: when a recording was sent in parts, some parts could be missing after a connection failure or a reload of the page.

### v0.12.14

- Outlook calendar for meeting bots: users with permission to send meeting bots can connect an Outlook calendar in the account settings. A bot is then sent to each chosen meeting about a minute before the start. Work, school and personal Microsoft accounts can be used, after an administrator has registered an app with Microsoft.
- The messages on the account page have the same design as in the rest of the app.
- Audio files are analyzed once after an upload instead of several times.
- New system setting `firefox_direct_pages`, off by default, for servers on a private address when pages are loaded incompletely in Firefox.
- Fixed: the download of a transcript from the WhisperX service could continue after the time limit or after a cancellation.
- For scripts: the old address `/recordings` is redirected to `/api/recordings`. The recordings are returned in pages of 25, and sign-in is required.

### v0.12.13

- Faster: the recording list is loaded first when Speakr is opened, with fewer requests. Text search, semantic search, bulk actions and the filters on the Ask Ambrose page are faster, with lower memory use.
- The lite image is about 20% smaller.
- Fixed: newer search results could be replaced by those of an earlier search, and another recording could be opened or the upload dialog closed when the recording list was updated.
- Fixed: in the bubble view, other speakers with "me" in their name, such as James, were shown as the current user.
- Shared recordings: only the tags and folders that can be used are offered in the menus.
- Automatic deletion: for some group tags added before v0.12.12, there is no record of who added the tag. Recordings are no longer deleted earlier because of such a tag. To apply the full retention period, the owner can remove the tag and add the tag again.
- The installation guide and other pages of the documentation are corrected.

### v0.12.12

- Security: re-share permission is now required when an editor adds a group tag to a shared recording or moves the recording into a group folder. The retention of a recording depends only on tags added by its owner.
- Security: all earlier access to an account ends when the account is linked to SSO by email address for the first time, unless the address was confirmed through a verification email.
- Security: with a scoped API token, the `share` and `delete` scopes are now required for all actions with the same effect. An API token can no longer be used to set a password, change an email address, grant administrator rights or link SSO.
- Security: forwarded headers are accepted only from private network addresses or from the addresses in `TRUSTED_PROXIES`. If the reverse proxy connects from a public address, the address must be added there before the update.
- Webhooks are sent directly, also when `HTTP_PROXY` or `HTTPS_PROXY` is set.
- Speakers can be merged again in the Android app and through API v1.

[Full release notes](https://github.com/murtaza-nasir/speakr/releases/tag/v0.12.15) · [All releases](https://github.com/murtaza-nasir/speakr/releases)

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
- **AI/ML**: connector-based transcription and OpenAI-compatible text and embedding APIs (including OpenRouter and Ollama)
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

By submitting a pull request, you agree to our [Contributor License Agreement (CLA)](CLA.md). This ensures we can maintain our dual-license model (AGPLv3 and Commercial). You retain copyright ownership of your contribution — the CLA simply grants us permission to include it in both the open source and commercial versions of Speakr. A reminder is posted on every open PR.

**See our [Contributing Guide](CONTRIBUTING.md) for complete details on:**
- How the CLA works and why we need it
- Step-by-step contribution process
- Development setup instructions
- Coding standards and best practices
