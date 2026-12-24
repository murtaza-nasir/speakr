# Welcome to Speakr

Speakr is a powerful self-hosted transcription platform that helps you capture, transcribe, and understand your audio content. Whether you're recording meetings, interviews, lectures, or personal notes, Speakr transforms spoken words into valuable, searchable knowledge.

<div style="max-width: 80%; margin: 2em auto;">
  <img src="assets/images/screenshots/main-view.png" alt="Main Interface" style="border-radius: 8px; box-shadow: 0 4px 12px rgba(0,0,0,0.1);">
</div>

!!! success "Latest Release: v0.12.15: one meeting bot for several users"
    When several users ask for a bot in the same meeting, one bot is sent. Owners can change or end every share of their recordings. All browsers can be signed out at the same time.

    See the [full release notes](https://github.com/murtaza-nasir/speakr/releases/tag/v0.12.15) for details.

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

!!! info "Version 0.12.15"
    - Meeting bots: when several users ask for a bot in the same meeting, one bot is sent. The recording can be shared with these users, or each user receives a separate recording.
    - Administrators see a warning when more bots are needed for the coming calendar meetings than the limits allow.
    - Sharing: owners can turn off editing and re-sharing for every share of their recordings, or revoke the share. Only the owner of a recording can trim it.
    - New option in the account settings to sign out of all browsers. Administrators can set the default or turn the option on for all accounts.
    - An API key can be entered for a WhisperX service (0.5.3 or later).
    - The Docker image is smaller. `bash`, `apt` and `pip` are no longer included.
    - Fixed: when a recording was sent in parts, some parts could be missing after a connection failure or a reload of the page.

!!! info "Version 0.12.14"
    - Outlook calendar for meeting bots: users with permission to send meeting bots can connect an Outlook calendar in the account settings. A bot is then sent to each chosen meeting about a minute before the start. Work, school and personal Microsoft accounts can be used, after an administrator has registered an app with Microsoft.
    - The messages on the account page have the same design as in the rest of the app.
    - Audio files are analyzed once after an upload instead of several times.
    - New system setting `firefox_direct_pages`, off by default, for servers on a private address when pages are loaded incompletely in Firefox.
    - Fixed: the download of a transcript from the WhisperX service could continue after the time limit or after a cancellation.
    - For scripts: the old address `/recordings` is redirected to `/api/recordings`. The recordings are returned in pages of 25, and sign-in is required.

!!! info "Version 0.12.13 - faster lists and searches"
    - Faster: the recording list is loaded first when Speakr is opened, with fewer requests. Text search, semantic search, bulk actions and the filters on the Ask Ambrose page are faster, with lower memory use.
    - The lite image is about 20% smaller.
    - Fixed: newer search results could be replaced by those of an earlier search, and another recording could be opened or the upload dialog closed when the recording list was updated.
    - Fixed: in the bubble view, other speakers with "me" in their name, such as James, were shown as the current user.
    - Shared recordings: only the tags and folders that can be used are offered in the menus.
    - Automatic deletion: for some group tags added before v0.12.12, there is no record of who added the tag. Recordings are no longer deleted earlier because of such a tag. To apply the full retention period, the owner can remove the tag and add the tag again.
    - The installation guide and other pages of the documentation are corrected.

!!! info "Version 0.12.12 - security fixes"
    - Security: re-share permission is now required when an editor adds a group tag to a shared recording or moves the recording into a group folder. The retention of a recording depends only on tags added by its owner.
    - Security: all earlier access to an account ends when the account is linked to SSO by email address for the first time, unless the address was confirmed through a verification email.
    - Security: with a scoped API token, the `share` and `delete` scopes are now required for all actions with the same effect. An API token can no longer be used to set a password, change an email address, grant administrator rights or link SSO.
    - Security: forwarded headers are accepted only from private network addresses or from the addresses in `TRUSTED_PROXIES`. If the reverse proxy connects from a public address, the address must be added there before the update.
    - Webhooks are sent directly, also when `HTTP_PROXY` or `HTTPS_PROXY` is set.
    - Speakers can be merged again in the Android app and through API v1.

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