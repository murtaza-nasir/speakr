# Welcome to Speakr

Speakr is a powerful self-hosted transcription platform that helps you capture, transcribe, and understand your audio content. Whether you're recording meetings, interviews, lectures, or personal notes, Speakr transforms spoken words into valuable, searchable knowledge.

<div style="max-width: 80%; margin: 2em auto;">
  <img src="assets/images/screenshots/main-view.png" alt="Main Interface" style="border-radius: 8px; box-shadow: 0 4px 12px rgba(0,0,0,0.1);">
</div>

!!! success "Latest Release: v0.12.9: security fixes, faster pages"
    A merge in which the originals are deleted is accepted from a scoped API token only with the `delete` scope. While usernames are hidden, a recipient who may share a recording onward is no longer given the usernames of the owner and of the other recipients; see [system settings](admin-guide/system-settings.md). Fewer database queries are made for the System statistics tab, the recording page, the processing queue panel and search.

    See the [full release notes](https://github.com/murtaza-nasir/speakr/releases/tag/v0.12.9) for details.

## Quick Navigation

<div class="grid cards">
  <div class="card">
    <h3>Getting Started</h3>
    <p>New to Speakr? Start here for a quick overview and setup guide.</p>
    <a href="getting-started" class="card-link">Get Started →</a>
  </div>
  
  <div class="card">
    <h3>Installation</h3>
    <p>Step-by-step instructions for Docker and manual installation.</p>
    <a href="getting-started/installation" class="card-link">Install Now →</a>
  </div>
  
  <div class="card">
    <h3>User Guide</h3>
    <p>Learn how to <a href="user-guide/recording">record</a>, <a href="user-guide/transcripts">transcribe</a>, and manage your audio content.</p>
    <a href="user-guide/" class="card-link">Learn More →</a>
  </div>
  
  <div class="card">
    <h3>Admin Guide</h3>
    <p>Configure <a href="admin-guide/user-management">users</a>, <a href="admin-guide/prompts">system settings</a>, and manage your instance.</p>
    <a href="admin-guide/" class="card-link">Configure →</a>
  </div>
  
  <div class="card">
    <h3>FAQ</h3>
    <p>Find answers to commonly asked questions about Speakr.</p>
    <a href="faq" class="card-link">View FAQ →</a>
  </div>
  
  <div class="card">
    <h3>Troubleshooting</h3>
    <p>Solutions for <a href="troubleshooting#transcription-problems">transcription issues</a> and <a href="troubleshooting#performance-issues">performance problems</a>.</p>
    <a href="troubleshooting" class="card-link">Get Help →</a>
  </div>
</div>

## Core Features

Speakr takes a recording from raw audio to organized, searchable, shareable knowledge. The pipeline:

<div class="feature-grid">
  <div class="feature-card">
    <h4>Capture</h4>
    <ul>
      <li><a href="user-guide/recording">Mic, system/tab audio, or both mixed</a></li>
      <li>Hours-long server-side recording sessions</li>
      <li>Drag-and-drop upload and black-hole auto-import</li>
    </ul>
  </div>

  <div class="feature-card">
    <h4>Transcribe</h4>
    <ul>
      <li><a href="features#multi-engine-support">Bring your own engine: WhisperX, OpenAI, Mistral, AssemblyAI, Tencent, audio.cpp and custom ASR</a></li>
      <li><a href="features#speaker-diarization">Speaker diarization</a> and <a href="features#speaker-management">voice profiles</a> (every backend that returns speaker embeddings, such as WhisperX or OpenASR from openasr#379 onward)</li>
      <li><a href="features#language-support">Auto-detect plus the full Whisper language list</a></li>
      <li>Custom vocabulary and hotwords (most effective with WhisperX)</li>
    </ul>
  </div>

  <div class="feature-card">
    <h4>Understand</h4>
    <ul>
      <li><a href="features#automatic-summarization">Customizable AI summaries</a></li>
      <li>Event extraction and per-recording chat</li>
      <li><a href="user-guide/inquire-mode">Ask Ambrose: semantic search across everything</a></li>
    </ul>
  </div>

  <div class="feature-card">
    <h4>Organize</h4>
    <ul>
      <li><a href="features#tagging-system">Smart tags with custom prompts, stackable</a></li>
      <li>Folders and bulk operations</li>
      <li><a href="features#retention-policies-and-auto-deletion">Retention policies and auto-deletion</a></li>
    </ul>
  </div>

  <div class="feature-card">
    <h4>Collaborate</h4>
    <ul>
      <li><a href="user-guide/sharing">Granular internal sharing and public links</a></li>
      <li>Groups with auto-share group tags</li>
      <li><a href="features#single-sign-on-sso">Multi-user with Single Sign-On (OIDC)</a></li>
    </ul>
  </div>

  <div class="feature-card">
    <h4>Automate</h4>
    <ul>
      <li><a href="user-guide/api-reference">REST API v1 with Swagger UI</a></li>
      <li><a href="features#webhooks">Signed webhooks</a> on lifecycle events</li>
      <li>n8n, Zapier, Make integration</li>
    </ul>
  </div>
</div>

## Interactive Audio Synchronization

Experience seamless bidirectional synchronization between your audio and transcript. Click any part of the transcript to jump directly to that moment in the audio, or watch as the system automatically highlights the currently spoken text as the audio plays. Enable auto-scroll follow mode to keep the active segment centered in view, creating an effortless reading experience for even the longest recordings.

<div style="max-width: 90%; margin: 2em auto;">
  <img src="assets/images/screenshots/transcript-auto-follow.png" alt="Real-time audio-transcript synchronization" style="border-radius: 8px; box-shadow: 0 4px 12px rgba(0,0,0,0.1);">
  <p style="text-align: center; margin-top: 0.5rem; font-style: italic; color: #666;">Real-time transcript highlighting synchronized with audio playback, with auto-scroll follow mode</p>
</div>

Learn more about [audio synchronization features](user-guide/transcripts.md#audio-synchronization-and-follow-mode) in the user guide.

!!! tip "Transform Your Recordings with Custom Tag Prompts"
    Tags aren't just for organization - they transform content. Create a "Recipe" tag to convert cooking narration into formatted recipes. Use "Study Notes" tags to turn lecture recordings into organized outlines. Stack tags like "Client Meeting" + "Legal Review" for combined analysis. Learn more in the [Custom Prompts guide](admin-guide/prompts.md#creative-tag-prompt-use-cases).

## Latest Updates

!!! info "Version 0.12.9 - security fixes, faster pages"
    - Security: a merge in which the originals are deleted is accepted from a scoped API token only with the `delete` scope. While usernames are hidden, a recipient who may share a recording onward is no longer given the usernames of the owner and of the other recipients. A meeting bot webhook with a body over 256 KiB is refused.
    - Fixed: a value of the wrong type in a native sign-in or templates API request is answered with 400, and the path of the migration script in `scripts/migrate_docker.sh` is corrected.
    - Faster: fewer database queries are made for the System statistics tab, the recording page, the processing queue panel, and keyword and semantic search, and an uploaded file is inspected with fewer ffprobe runs.
    - Processing jobs: a job that follows another job, such as the summary after a transcription, is started without the wait of up to one second.

!!! info "Version 0.12.8 - SSO group rules, attachment extension list"
    - SSO group rules: access and the administrator role can be decided by the groups of the identity provider, with `SSO_ALLOWED_GROUPS`, `SSO_ADMIN_GROUPS`, `SSO_GROUPS_CLAIM` and `SSO_SCOPES`. The settings for Microsoft Entra ID, Keycloak, Authentik and Authelia are in the [SSO guide](https://murtaza-nasir.github.io/speakr/admin-guide/sso-setup/#access-and-administrators-from-groups).
    - Attachment extensions: an administrator can limit the extensions of attached files in Admin > System settings (`allowed_attachment_extensions`).
    - Fixed on SQLite: a saved speaker, tag, group or username with a capital letter outside ASCII, such as "Иван" or "Élodie", is found by its name again. Duplicate speakers from earlier versions can be merged with `scripts/merge_duplicate_speakers.py`; see [troubleshooting](https://murtaza-nasir.github.io/speakr/troubleshooting/).
    - Fixed: the admin dashboard in Safari on iPhone, the advice for a "File too large" error, and repeated uploads to the transcription service after a 504 answer.
    - Merge: at most 20 recordings can be merged at once, deleting the originals is offered only to users who may delete recordings, and the storage quota is checked.
    - Security: the session is renewed at sign-in, native SSO sign-in and attachment handling are checked more strictly, a tag or folder filter is applied only for tags and folders that the user can see, and the addresses of the meeting bot service are validated.

!!! info "Version 0.12.7 - API v1 tag parity, user preferences, capability flags"
    - API v1 user preferences: `GET /api/v1/users/me` now returns saved AI prompt, language, calendar extraction, and summary-notes preferences (`summary_prompt`, `title_prompt`, `transcription_language`, `output_language`, `extract_events`, `summary_include_notes`) so native mobile clients load your existing account settings accurately.
    - API v1 tag parity: `GET / POST / PUT /api/v1/tags` now persist and return full tag processing, retention, and watch-folder fields (`default_transcription_model`, `default_hotwords`, `default_initial_prompt`, `retention_days`, `protect_from_deletion`, `is_auto_process`) matching Speakr Web.
    - Capability discovery: `GET /api/v1/capabilities` now reports `auto_export` and `auto_processing` feature flags so clients only display export templates and watch-folder tag controls when enabled on the server.

!!! info "Version 0.12.6 - Android app support, API v1 parity, performance improvements"
    - Official Android app support: [Speakr for Android](https://github.com/murtaza-nasir/speakr-android) connects directly to your self-hosted Speakr server on phones, foldables and tablets. API v1 now exposes the full set of endpoints needed by native mobile clients, including attachments, internal sharing, notifications, processing jobs, templates, API tokens, speaker voice suggestions, recording merges, usage summaries and Inquire sessions.
    - Native mobile SSO: server-mediated PKCE sign-in works out of the box for native clients whenever SSO is enabled on Speakr, through `/api/v1/auth/native-config` and `/api/v1/auth/sso/exchange`. Deployments that prefer direct OIDC sign-in from the client can configure `SSO_NATIVE_CLIENT_ID` (and `SSO_NATIVE_SERVER_FLOW`) in `.env`.
    - Database and API performance: added 15 missing indexes on foreign keys across recordings, events, shares, speakers, folders, tags, tokens and templates (`0016_hot_foreign_key_indexes`). The startup check for unindexed Inquire recordings now uses a single SQL anti-join instead of scanning every recording row. Listing recordings, reading the changes feed, searching and fetching `/api/v1/stats` avoid loading full transcript, summary and embedding columns when they are not needed, and bulk recording, tag and speaker operations now batch their database queries.
    - Web app responsiveness: startup fetches no longer wait on initial-prompt templates before loading the library, background polling for notifications, reprocessing, the job queue, admin jobs and summary follow-ups pauses while the browser tab is hidden and refreshes when the tab returns to the foreground, and redundant reactive watchers were removed.

!!! note "Earlier releases"
    Release notes for earlier versions are on the [GitHub Releases page](https://github.com/murtaza-nasir/speakr/releases).

## Getting Help

Need assistance? We're here to help:

<div class="help-grid">
  <div class="help-card">
    <h4>Documentation</h4>
    <p>You're already here! Browse our comprehensive guides:</p>
    <ul>
      <li><a href="faq">Frequently Asked Questions</a></li>
      <li><a href="troubleshooting">Troubleshooting Guide</a></li>
      <li><a href="user-guide/">User Documentation</a></li>
      <li><a href="admin-guide/">Admin Documentation</a></li>
    </ul>
  </div>
  
  <div class="help-card">
    <h4>Community</h4>
    <p>Connect with other users and get support:</p>
    <ul>
      <li><a href="https://github.com/murtaza-nasir/speakr/issues">Report Issues</a></li>
      <li><a href="https://github.com/murtaza-nasir/speakr/discussions">Join Discussions</a></li>
      <li><a href="https://github.com/murtaza-nasir/speakr">Star on GitHub</a></li>
    </ul>
  </div>
</div>

---

Ready to transform your audio into actionable insights? [Get started now](getting-started.md) →