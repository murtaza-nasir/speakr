# Welcome to Speakr

Speakr is a powerful self-hosted transcription platform that helps you capture, transcribe, and understand your audio content. Whether you're recording meetings, interviews, lectures, or personal notes, Speakr transforms spoken words into valuable, searchable knowledge.

<div style="max-width: 80%; margin: 2em auto;">
  <img src="assets/images/screenshots/main-view.png" alt="Main Interface" style="border-radius: 8px; box-shadow: 0 4px 12px rgba(0,0,0,0.1);">
</div>

!!! success "Latest Release: v0.12.5: file attachments, speaker stats in the Summary tab"
    The owner of a recording can attach files, such as slides or an agenda, in the Notes tab; see [files](user-guide/transcripts.md#files). Attachments are off by default and are switched on by an administrator; see [recording attachments](admin-guide/system-settings.md#recording-attachments). The speaker stats of a recording are in a folded section of the Summary tab, in place of the Stats tab; see [recording stats](user-guide/transcripts.md#recording-stats).

    See the [full release notes](https://github.com/murtaza-nasir/speakr/releases/tag/v0.12.5) for details.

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

!!! info "Version 0.12.5 - file attachments, speaker stats in the Summary tab"
    - File attachments: the owner of a recording can attach files, such as slides, an agenda or a spreadsheet. The files are listed in a Files section of the Notes tab, and everyone with access to the recording can download them. Attachments are off by default and are switched on in Admin > System settings (`enable_attachments`). The default limits of 10 MB per file and 20 files per recording can be changed in System settings. Files can be included in a public share link with an option on the link. See the [files guide](https://murtaza-nasir.github.io/speakr/user-guide/transcripts/#files) and the [attachment settings](https://murtaza-nasir.github.io/speakr/admin-guide/system-settings/#recording-attachments).
    - Speaker stats: the stats of a recording are in a folded section of the Summary tab, in place of the Stats tab. The length, the number of speakers and the word count are shown in the heading of the closed section.
    - Account preferences: speaker stats can be hidden, and the stats section and the files section can each be placed at the top or at the bottom of the tab.
    - Merge: when recordings are merged and the originals are deleted, the files of the originals are moved to the merged recording. A merge is refused when the recordings together have more files than the limit per recording.
    - Processing queue: the panel is closed when the last row is cleared.

!!! info "Version 0.12.4 - local voice embeddings, automatic transcript corrections"
    - Local voice embeddings: for a transcription service that returns speaker labels without voice embeddings, the embeddings can be computed inside Speakr with an included CPU model (CAM++). Speakers of a chunked recording are then matched across chunks, and names are suggested from saved voice profiles. The setting is off by default and is switched on in Admin > System settings. See the [model configuration guide](https://murtaza-nasir.github.io/speakr/admin-guide/model-configuration).
    - Automatic transcript corrections: a recurring misspelling of a name or term can be corrected with a rule in Account > Prompt options. The rules are applied to each new transcript before the summary is written.
    - Tencent: enrolled speakers can be recognized by name. The enrolled voiceprint IDs are entered in the Tencent model profile.
    - OpenAI Transcribe: several expected languages can be entered as Language hints in the advanced options of a model profile.
    - Third-party notices: the components included in Speakr and their licenses are listed in `THIRD-PARTY-NOTICES.md`.
    - Fixed: overlapping turns of one speaker are counted once toward the speech minimum for chunk matching, and speech of a second speaker is excluded from the reference clips used for diarization of later chunks.

!!! info "Version 0.12.3 - start without transcription variables, speaker labels through OpenRouter"
    - Speakr can be started without transcription variables in `.env`. A default transcription model can be set in Admin > System settings > Transcription models, and administrators see a notice until a model is set.
    - OpenAI-compatible endpoints such as OpenRouter: speaker labels can be requested for a model of the OpenAI Whisper connector, hotwords can be sent as `keyterms`, and the largest file per request can be set. See the [model configuration guide](https://murtaza-nasir.github.io/speakr/admin-guide/model-configuration).
    - Chunked recordings: speakers are matched across chunks with the voice embeddings returned by the transcription service. The matching can be turned off with `MATCH_SPEAKERS_ACROSS_CHUNKS=false` or in System settings.
    - Chat: when a system message after the first position is rejected, later system messages are sent as user notes. With `FOLD_SYSTEM_MESSAGES=true` this form is used from the first request.
    - Secrets from files: every secret of the environment can be read from a file named in a `NAME_FILE` variable.
    - Duplicate uploads: with the new setting `replay_duplicate_uploads`, when an uploaded file already has a usable recording, that recording is returned. The setting is off by default.
    - Faster loading: text responses are compressed with gzip, the static files of a release are cached for 30 days, recording details are answered with ETags, and the conversion step is skipped when the uploaded file would be unchanged.
    - Selection mode: all recordings of the list or of a date group can be selected with one checkbox, and the row with the count is kept visible while the list is scrolled.
    - Fixed: stale speaker data after the retranscription of a chunked recording, and the "Record or upload" panel that was visible for a moment on every page load.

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