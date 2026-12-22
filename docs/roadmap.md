# Roadmap

Active areas of work and the longer-running pieces that have a design
proposal but not yet a shipped implementation. This page is updated as
items move from "planned" to "shipping" to "shipped".

If a feature you care about is not on this list, the right place to ask
is a GitHub discussion or issue. Roadmap order reflects design readiness
and community demand, not strict priority.

## Shipped releases

Speakr v0.12.12 is the current release. The notes of v0.12.12 and of every earlier
release are on the [GitHub Releases page](https://github.com/murtaza-nasir/speakr/releases).

### v0.10 and v0.11 in brief

- **v0.10** added the segment editor with a timeline and drafts, fast display
  of long transcripts, and settings for who can create groups and who users
  can find when sharing.
- **v0.11** added the phone layout, the processing queue, the audit log,
  keyboard shortcuts, one Transcription models settings section, the
  audio.cpp connector, and the offline recorder page.

### v0.12 in brief

- **v0.12.5 and v0.12.6** put speaker stats in a folded section of the
  Summary tab, added file attachments to recordings, and brought the
  official Android app with full API v1 parity for mobile clients.
- **v0.12.7 to v0.12.9** completed the API v1 parity for preferences, tags
  and capability flags, added SSO group rules and the attachment extension
  limit, and closed with security fixes and faster pages in v0.12.9.
- **v0.12.10 to v0.12.12** added optional LDAP and Active Directory sign-in
  and limited tokens created with a scoped token to its scopes and expiry
  (v0.12.10); refused uploaded playlists, kept a scoped token's limits with
  an invalid session cookie, and refused webhook addresses outside the
  public internet (v0.12.11); and closed with a security release that
  requires re-share permission to bring a shared recording into a group,
  requires the `share` and `delete` scopes for indirect sharing and
  deletion through API tokens, rechecks access when a job is retried or
  started, and fixes speaker merging in the Android app and API v1
  (v0.12.12).

### Shipped in v0.9.0

The first non-patch release in the v0.8 line. Everything in this
section is released and available. Full detail in the
[v0.9.0 release notes](https://github.com/murtaza-nasir/speakr/releases/tag/v0.9.0-alpha).

### Recording and capture

- **Multi-platform system audio capture.** Platform detection on click
  with a per-OS help guide (macOS BlackHole + Multi-Output Device,
  Windows "Share system audio", Linux pavucontrol + a one-line
  `pactl load-module module-virtual-source`). An honest capability
  matrix flags when full system audio isn't expected to work on the
  current browser / OS.
- **Multi-input recording.** A new Input devices picker lets you choose
  a primary microphone AND an optional "Also mix in" secondary device;
  Speakr mixes both streams via Web Audio into one track — the canonical
  way to record your voice plus a meeting's remote participants where the
  browser can't capture full system audio natively. Includes a toggle to
  disable Chrome's echo cancellation / noise suppression / auto-gain and
  virtual-audio-device discovery.
- **Server-side recording sessions (issue #287 c/d).** Long browser
  recordings stream chunks to the server during recording instead of
  holding everything in memory. The size-based cap is replaced by a
  configurable hours-based ceiling, and a page refresh prompts you to
  resume / finalize whatever was already uploaded.
  `RECORDING_SESSION_MAX_BYTES_PER_USER` is a per-user soft limit. Full
  setup, env-var reference, reverse-proxy guidance, and on-disk layout
  in [Recording Sessions](admin-guide/recording-sessions.md).
- **Failed-upload safety net.** When an in-app recording's upload fails,
  the audio is persisted to IndexedDB and retried automatically; once
  retries are exhausted (or IndexedDB is unavailable) it is handed back as
  a browser download, so the recording never silently disappears (issues
  #297, #287, #313). File uploads from disk are excluded — the original
  still exists, so nothing is persisted or downloaded for them.
- **File attachments on recordings (issue #174).** Shipped in v0.12.5.
  Files can be attached in the Notes tab once an administrator enables
  attachments, with per-file and per-recording limits and an optional
  extension allowlist; see [Recording attachments](admin-guide/system-settings.md#recording-attachments).

### Interface

- **Upload-modal redesign.** The upload view is a real modal overlay
  (not a full-screen takeover) with progressive disclosure of Options
  behind a chip summary, inline file preview with duration probe, a
  sticky-footer Upload action, last-used tag / folder / language
  auto-restore with clearable chips, and a mobile bottom-sheet with
  drag-to-dismiss.
- **Mobile UI rebuild.** The detail view on mobile is now a first-class
  member of the design system: 56 px bottom navigation, contextual icons
  in the chevron row, edge-to-edge content, sticky speaker pills, a
  sticky editor Cancel / Save footer, and audio-player polish.
- **Speaker stats.** Per-recording stats showing total length, speaker
  count, turns, and word count as headline cards, plus a per-speaker
  time / % / turns / words / WPM breakdown and a silence row. A fold of
  the Summary tab on desktop, a sheet on mobile.
- **Inquire `?upload=1` deep-link.** The "+ New Recording" button on the
  [Ask Ambrose](user-guide/inquire-mode.md) page now opens the main app's
  upload modal directly via a query param instead of dropping you on the
  empty list.
- **Audio-player position preference.** A new Display tab in account
  settings lets you choose whether the desktop audio player sits at the
  bottom (default) or top of the recording detail surface.
- **Design-system unification.** 22 bespoke modals moved onto shared
  `.modal-*` primitives; `.btn` + `.field` primitives across the app;
  native `<select>` dropdowns themed for dark mode; header consolidation;
  sidebar redesign; floating dockable chat panel.

### Backend and API

- **Webhooks (issue #275).** HMAC-SHA256-signed outbound notifications on
  recording lifecycle events. Each user manages their own webhook
  endpoints from Account settings → Webhooks (or programmatically via
  `/api/v1/webhooks`), with an SSRF guard against private IPs and
  exponential-backoff retries that auto-pause after repeated failures.
  Event types, signature-verification examples in Python / Node / bash,
  retry schedule, and env-var reference in
  [Webhooks](admin-guide/webhooks.md).
- **`GET /api/v1/users/me` (issue #281).** Companion apps and automation
  flows can identify the current user — and their group memberships —
  without scraping internal endpoints.
- **PWA Web Share Target (issue #285).** Install the PWA and pick Speakr
  from your phone's native share sheet to send a recording straight in.
- **Auto speaker labelling honoring the user threshold.** Automatic
  speaker labelling now respects the user-configured confidence
  threshold rather than a hard-coded default.

**Debounce of `recording.updated`.** Rapid edits (notes autosave,
retitling, tag changes) are folded into a pending `recording.updated`
delivery for the same recording and `fields_changed` when one has
not been attempted yet, so an autosave burst gives one delivery.
After a delivery has been attempted, further edits emit their own
event. A 30s per-recording debounce window was in the original
design but has not been implemented. Receivers that want to
deduplicate can group on `(recording_id, fields_changed)` within a
short window.

## Open ideas (not yet designed)

Feature requests that are on the radar but have not been worked through
in detail yet:

- **Watch-folder targeting.** Map a watch directory to a specific
  recording folder so files picked up by that folder are auto-routed
  (discussion #276).
- **Read-only watch folders.** Process audio files in place without
  moving them, useful for preservation projects and externally-managed
  storage (discussion #277).
- **Worker priority / fallback routing for hybrid transcription setups.**
  Schema changes required for proper worker identity tracking (issue
  #255).

## How to influence priority

- Open a feature request issue or a discussion describing the use case
  and the workflow it would enable. The richer the use case, the easier
  it is to design for.
- Reactions on existing issues / discussions help signal demand.
- For larger features, a design proposal in a discussion that you have
  thought through is the fastest path. Several items now shipped in
  v0.9.0 — webhooks and server-side recording sessions among them —
  reached design-and-build because someone cared enough to articulate
  what they needed.

## How releases are versioned

The version scheme is `v0.MINOR.PATCH`. Releases before v0.11.0 have an
`-alpha` suffix; from v0.11.0 the suffix is dropped.

- `MINOR` increments for larger feature batches. v0.9.0 was the first
  such bump in the v0.8 line — a coherent baseline rolling up the
  recording, mobile, and design-system work rather than another patch.
- `PATCH` increments for bug fixes, security patches, and small targeted
  features on top of the current minor.
- Security patches always ship as their own release, separate from
  feature work, so the security advisory record stays narrowly scoped.
