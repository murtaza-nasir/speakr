<div align="center">
  <img src="static/img/icon-192x192.png" alt="Speakr logo" width="88"/>
  <h1>Speakr</h1>
  <p><strong>Self-hosted transcription, summaries and search for recordings</strong></p>
  <p>
    <a href="https://github.com/murtaza-nasir/speakr/releases/latest"><img alt="Latest release" src="https://img.shields.io/badge/version-0.12.18-brightgreen.svg"></a>
    <a href="https://github.com/murtaza-nasir/speakr/actions/workflows/docker-publish.yml"><img alt="Docker build" src="https://github.com/murtaza-nasir/speakr/actions/workflows/docker-publish.yml/badge.svg"></a>
    <a href="https://hub.docker.com/r/learnedmachine/speakr"><img alt="Docker pulls" src="https://img.shields.io/docker/pulls/learnedmachine/speakr"></a>
    <a href="LICENSE"><img alt="License: AGPL v3" src="https://img.shields.io/badge/License-AGPL_v3-blue.svg"></a>
  </p>
  <p>
    <a href="#quick-start">Quick start</a> •
    <a href="#features">Features</a> •
    <a href="#use-cases">Use cases</a> •
    <a href="https://murtaza-nasir.github.io/speakr">Documentation</a> •
    <a href="https://murtaza-nasir.github.io/speakr/screenshots">Screenshots</a> •
    <a href="https://github.com/murtaza-nasir/speakr/releases">Releases</a>
  </p>
</div>

Speakr is a web application for recording, transcribing and summarizing meetings, interviews, lectures and conversations. Transcripts are linked to the audio and can show who said what. Questions can be asked about one recording or about the whole library.

Recordings are stored on the server where Speakr is installed. Local models or cloud services can be used for transcription and summaries.

<div align="center">
  <img src="docs/assets/images/screenshots/main-view.png" alt="A recording with its summary and transcript" width="820"/>
</div>

## Features

**Recording and upload**
- Record the microphone, the audio of a browser tab or the system, or both together. Audio is sent to the server during the recording, so long sessions are kept after a page reload.
- Send a bot to a Teams, Zoom, Google Meet or Webex meeting, from a link or from a connected Outlook calendar. A separate [meeting-bot service](https://murtaza-nasir.github.io/speakr/admin-guide/meeting-bots/) is required.
- Upload audio and video files, or import files automatically from a watched folder.

**Transcription**
- Use a [self-hosted or cloud transcription service](#transcription-services), with automatic language detection.
- Identify speakers. With voice profiles, known speakers are named automatically in new recordings.
- Improve the spelling of names and technical terms with custom vocabulary and automatic corrections.
- Click a line of the transcript to play the audio from that point.

**Summaries and questions**
- Create summaries with a separate prompt for each recording, tag or folder.
- Extract action items and calendar events.
- Ask Ambrose, the built-in assistant, about one recording or the whole library. Answers are linked to the cited passages.

**Organization and sharing**
- Sort recordings into folders and tags. A tag can have its own summary prompt, transcription settings and retention period.
- Share recordings with other users, with groups or through a public link. Editing and re-sharing are separate permissions.
- Export transcripts and summaries automatically, for example to an Obsidian vault.

**Administration and integration**
- Sign in with a password, single sign-on (OIDC), or LDAP and Active Directory.
- Set usage budgets, storage quotas and retention rules, and review the audit log.
- Connect other software through the [REST API](https://murtaza-nasir.github.io/speakr/user-guide/api-reference/) and signed [webhooks](https://murtaza-nasir.github.io/speakr/admin-guide/webhooks/).

The interface is available in English, Chinese, French, German, Latvian, Portuguese, Russian and Spanish. All features are described in the [documentation](https://murtaza-nasir.github.io/speakr/features/).

## Screenshots

<table align="center">
  <tr>
    <td align="center"><img src="docs/assets/images/screenshots/main-view-chat-notes.png" alt="Recording with chat and notes" width="400"/><br><sub>Chat and notes beside a recording</sub></td>
    <td align="center"><img src="docs/assets/images/screenshots/inquire-semantic-search.png" alt="Ask Ambrose page" width="400"/><br><sub>Questions about the whole library</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/assets/images/screenshots/main-view-video.png" alt="Video with transcript" width="400"/><br><sub>Video with a synchronized transcript</sub></td>
    <td align="center"><img src="docs/assets/images/screenshots/main-view-stats.png" alt="Recording statistics" width="400"/><br><sub>Speaking time and other statistics</sub></td>
  </tr>
</table>

More images, including the phone layout, are in the [screenshot gallery](https://murtaza-nasir.github.io/speakr/screenshots).

## Quick start

Docker 20.10 and Docker Compose 2.0 or later are required, on a 64-bit Intel, AMD or ARM Linux host with at least 4 GB of memory and 20 GB of free disk space.

1. Download the configuration files:

   ```bash
   mkdir speakr && cd speakr
   mkdir -p uploads instance
   curl -fL -o docker-compose.yml https://raw.githubusercontent.com/murtaza-nasir/speakr/master/config/docker-compose.example.yml
   curl -fL -o .env https://raw.githubusercontent.com/murtaza-nasir/speakr/master/config/env.example
   ```

2. Enter these values in `.env`:

   | Variable | Value |
   |---|---|
   | `ADMIN_PASSWORD` | Password of the first administrator account. Registration is turned off in the template, so nobody can sign in without this account. |
   | `TRANSCRIPTION_API_KEY` or `ASR_BASE_URL` | API key of a cloud transcription service, or the address of a self-hosted service. If the self-hosted service requires a key, also set `ASR_API_KEY`. |
   | `TEXT_MODEL_API_KEY` | API key for summaries, titles and chat, for example from OpenRouter or OpenAI. A key is not required for a local model server without authentication. |

3. Start Speakr and open `http://localhost:8899`:

   ```bash
   docker compose up -d
   ```

Two images are available. `learnedmachine/speakr:latest` is about 4.4 GB. `learnedmachine/speakr:lite` is about 725 MB and does not include PyTorch. With the lite image, text search is used on the Ask Ambrose page unless an embedding service is set with `EMBEDDING_BASE_URL`.

All settings, reverse proxies, PostgreSQL and updates are described in the [installation guide](https://murtaza-nasir.github.io/speakr/getting-started/installation).

## Transcription services

| Service | Location | Speaker labels | Voice profiles |
|---|---|---|---|
| [WhisperX](https://github.com/murtaza-nasir/whisperx-asr-service) (recommended) | Own server with a GPU | Yes | Yes |
| OpenASR | Own server | Yes | Yes, if turned on in OpenASR |
| VibeVoice | Own server | Yes | Optional ¹ |
| audio.cpp | Own server | Depends on the model | Optional ¹ |
| OpenAI, Azure OpenAI | Cloud | With a diarization model | Optional ¹ |
| Mistral Voxtral, AssemblyAI, Tencent Cloud, Alibaba FunASR, Mossland | Cloud | Yes | Optional ¹ |
| Other services with the OpenAI Whisper API | Own server or cloud | No | No |

¹ With the [local speaker model](https://murtaza-nasir.github.io/speakr/admin-guide/model-configuration#optional-local-speaker-embeddings), which is included in Speakr and turned off by default.

The settings for each service are in the [installation guide](https://murtaza-nasir.github.io/speakr/getting-started/installation#comparison-of-transcription-services). Any OpenAI-compatible service, including OpenRouter and Ollama, can be used for summaries, titles and chat.

## Use cases

| Use case | Example |
|---|---|
| **Team meetings** | Recordings with a group tag are shared with the team. Routine meetings are deleted after 14 days, and recordings of important decisions are protected from deletion. |
| **Tabletop role-playing games** | The sessions of a campaign, for example in Dungeons & Dragons, are recorded. With voice profiles, players are recognized in later sessions and the transcript shows who said what. A tag with a custom prompt is used to create a recap with events, characters and open quests. |
| **Research interviews** | Transcripts with speaker names are exported to a notes application. The recordings are protected from deletion. |
| **Lectures** | A "Study notes" tag is used to create an outline with concepts, definitions and examples. |
| **Client conversations** | A recording is shared with a colleague for viewing only and is deleted after the required retention period. |
| **Family and personal memories** | Trips, stories and events are shared with a family group and kept permanently. |

More examples are in the guides on [custom prompts](https://murtaza-nasir.github.io/speakr/admin-guide/prompts#creative-tag-prompt-use-cases), [sharing](https://murtaza-nasir.github.io/speakr/user-guide/sharing#real-world-scenarios) and [automatic export](https://murtaza-nasir.github.io/speakr/user-guide/transcript-templates).

## Apps

- **Android:** [Speakr for Android](https://github.com/murtaza-nasir/speakr-android) is the official app for phones, foldables and tablets, with background recording and offline access.
- **Other devices:** Speakr can be installed from the browser as a [progressive web app](https://murtaza-nasir.github.io/speakr/user-guide/pwa).
- **Mailr:** [Mailr](https://github.com/murtaza-nasir/mailr) is a self-hosted webmail application that I also develop. With a connected Speakr server, recordings are shown beside the related meetings and emails.

The following apps are developed and maintained by members of the community. I have not tested these apps.

| App | Platform | Description |
|---|---|---|
| [Minutes for Speakr](https://github.com/Inrego/SpeakrApp) | Android, Windows | Recording on the device, with automatic recording and folder uploads |
| [MeetingRecorder](https://github.com/Feridoun/MeetingRecorder) | Windows | Tray app for recording both sides of a call |
| [Mimio](https://github.com/i-iooi-i/Mimio) | Windows | Desktop client with a floating recorder, in English and Simplified Chinese |
| [speakr-mcp](https://github.com/jjsmackay/speakr-mcp) | MCP server | Access to recordings for AI assistants such as Claude Code |

## Latest Release (v0.12.18)

- Live text: a draft of the spoken text can be shown while a recording is made in the browser. Questions about the recording so far can be asked in the Ambrose tab. An administrator can turn on live text with `ENABLE_LIVE_TEXT=true`.
- With `LIVE_TEXT_AS_TRANSCRIPT=true`, the live text is used as the transcript, without a second transcription of the recording. When speaker labels are on, version 0.7.1 or later of the WhisperX ASR service is required.
- The live text of a running recording can be read through the API.
- Approval by an administrator can be required for new accounts (`REGISTRATION_REQUIRES_APPROVAL=true`).

[Full release notes](https://github.com/murtaza-nasir/speakr/releases/tag/v0.12.18) · [All releases](https://github.com/murtaza-nasir/speakr/releases)

## Help and contributions

- **Questions and ideas:** [GitHub Discussions](https://github.com/murtaza-nasir/speakr/discussions)
- **Bugs:** [GitHub Issues](https://github.com/murtaza-nasir/speakr/issues). Please check the [troubleshooting guide](https://murtaza-nasir.github.io/speakr/troubleshooting) and the [FAQ](https://murtaza-nasir.github.io/speakr/faq) first.
- **Security problems:** [private report](https://github.com/murtaza-nasir/speakr/security/advisories/new)
- **Code, documentation and translations:** see the [contributing guide](CONTRIBUTING.md). By submitting a pull request, you agree to the [Contributor License Agreement](CLA.md). You keep the copyright to your contribution.

Speakr is built with Python (Flask), Vue 3 and Tailwind CSS, with SQLite or PostgreSQL as the database.

## License

Speakr is available under two licenses:

- **[GNU Affero General Public License v3.0](LICENSE):** Speakr can be used, changed and distributed under the terms of this license. If you run a modified version on a server for other people, you must offer them the source code of your version.
- **Commercial license:** A separate license is available for organizations that cannot comply with the AGPL, for example when Speakr is included in a proprietary product. Please contact the maintainer.

Third-party components are listed in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
