# Recording and Uploading Audio

Speakr provides two powerful ways to add content to your library: uploading existing audio files for transcription or recording new audio directly in your browser. Both methods include the same powerful features for organization, [tagging](settings.md#tag-management-tab), and processing. After recording, you can [work with transcriptions](transcripts.md) and use [AI features](../features.md#ai-powered-intelligence).

## Important: Browser Requirements for Recording

Browser security features affect your ability to record audio, especially system audio. Most browsers require HTTPS for audio capture (localhost is a permitted exception). If you're accessing Speakr over HTTP from another machine on your network, you may need to configure your browser to allow audio recording on insecure connections — instructions are at the bottom of this page.

When recording system audio, you'll grant screen sharing permission and tick a **"Share system audio"** (or **"Share tab audio"**) checkbox in the share dialog. Different browsers phrase the checkbox slightly differently but the option is always there for the capture modes that work on your platform — see the [platform support matrix](#platform-support-matrix) below for which capture modes work on which OS / browser combinations.

## Accessing the Upload Modal

Click the **+ New Recording** button in the top navigation bar (or from the empty-state landing card, or via the deep-link from the Ask Ambrose page). This opens the upload modal over your recordings list or the open recording's detail view — backdrop click and Esc dismiss without uploading.

![Upload Modal](../assets/images/screenshots/upload-modal.png)

## Uploading Audio Files

The upload interface provides a simple drag-and-drop area at the top of the screen. You can either drag audio files directly from your file manager onto this area, or click the area to open a file browser and select files.

Speakr supports a [wide range of audio and video formats](../faq.md#what-audio-formats-does-speakr-support). Common audio formats like MP3, WAV, M4A, FLAC, AAC, OGG, and WebM audio (`.weba`, as browsers save audio-only WebM) work perfectly. You can also upload video files including MP4, MOV, and AVI, and Speakr will extract and process the audio track. Mobile recordings in formats like AMR, 3GP, and 3GPP are also supported. The default file size limit is 250MB, though this can be configured by your administrator in [system settings](../admin-guide/system-settings.md#maximum-file-size). For files over 25MB with OpenAI, see [chunking configuration](../troubleshooting.md#files-over-25mb-fail-with-openai).

!!! info "Automatic Audio Compression"
    Speakr automatically compresses lossless uploads (WAV, AIFF) to save storage space. A 250MB WAV file typically becomes ~50MB after compression. This happens transparently on upload - you don't need to pre-convert your files. Already-compressed formats like MP3 are kept as-is. See [audio compression settings](../admin-guide/system-settings.md#audio-compression) for configuration options.

When you upload a file, it immediately appears in the upload queue with a progress bar showing the upload status. Once uploaded, you can add [tags](settings.md#tag-management-tab), set a custom title, and configure processing options before starting transcription. Tags can include [custom AI prompts](../admin-guide/prompts.md) for specialized processing.

### Processing Queue

Every file that is uploaded, converted, transcribed, summarized or translated has a row in the processing queue. While the queue has rows, a one-line indicator is shown at the foot of the recording list, for example "2 processing · 1 queued · 1 failed". Failures are counted in red. The indicator cannot be closed. The indicator and the open panel are removed from the page when the queue is empty, for example after **Clear finished** on the last rows.

![Processing queue](../assets/images/screenshots/processing-queue.png)

The panel of the queue is opened with a click on the indicator, and it is opened automatically when an upload or a recording is started. The panel is docked at the foot of the recording list: the list is shortened and can still be scrolled, and no recording is covered. With **Minimize** in the header of the panel, or with Esc, the panel is reduced to the indicator again.

| Layout | Indicator | Panel |
|---|---|---|
| Recording list shown | At the foot of the list | Docked at the foot of the list |
| Recording list collapsed | In the top bar, in a shorter form such as "3 in queue · 1 failed" | Under the top bar |
| Desk theme | In the status bar | At the foot of the list, or above the status bar while the list is collapsed |
| Phone | A strip above the player, and at the foot of the recording list | A sheet from the bottom edge |

On a phone, the queue is opened as a sheet:

![Processing queue on a phone](../assets/images/screenshots/mobile-processing-queue.png)

The rows are grouped in this order: **Active**, **Waiting**, **Failed**, **Recently finished**. The following is given for each row:

- **Stage**: Uploading (or Checking while the server processes an upload), Converting, Assembling (joining the parts of an upload), Joining (merging recordings), Transcribing, Titling, Summarizing, Translating, Indexing, Trimming, or Downloading (fetching a meeting bot recording). For a waiting file, the place in its queue is given, for example "Queued #2 for transcription". A step reported by the transcription service is added after the stage, for example "Transcribing · aligning".
- **Progress**: a number is given only where a measured one exists. These are the uploaded share of a file, the finished parts of a long recording that is transcribed in parts ("3 of 8"), the finished parts of a translation, and the share reported by a transcription service that measures it. In every other case a moving bar is shown with the time since the step started. Remaining time is never estimated.
- **Result**: finished files stay in the list for an hour, with the time since the end. Failed files are listed with the reason, on up to two lines; the full text is shown when the pointer rests on it. A finished file with the same content as an earlier upload is marked "Duplicate file".

A file with the same content as one of your earlier uploads is stored again by default, and its row is marked "Duplicate file". When the administrator has turned on the replay of duplicate uploads (`replay_duplicate_uploads`), the file is not stored a second time. Its row then stands for the earlier recording, with the notice "Already uploaded. The existing recording was kept.", and a click on the row opens that recording. **Upload as a new copy** on the row stores the file as a second recording. An earlier recording that failed, is archived or has lost its audio is not reused, and neither is one that was made with other upload options (language, speaker counts, hotwords, prompt, model). Files from the watch folder and recordings of meeting bots are always stored.

The actions of a row depend on its group:

| Group | Actions |
|---|---|
| Active, Waiting | Open the recording. Cancel, where the job allows it (see below). |
| Failed | **Retry**. Open the recording. **Delete**: the row is removed; for a failed new upload, the recording and its audio are deleted with it. A recording refused because the storage is full has **Upload again** and **Save to Downloads** (see [Uploads When the Storage Is Full](#uploads-when-the-storage-is-full)). |
| Recently finished | Open the recording, also with a click on the row. Remove the row from the list. |

With **Clear finished** and **Clear failed**, all rows of the group are removed in one step. Cleared failed rows are removed from the list only; the recordings stay in the library, where each can be reprocessed or deleted.

Jobs that another user started on your recording, for example a new summary, are listed as well. You can cancel them and remove them from the list. Only the user who started a failed job, or an administrator, can retry it.

After a reload of the page, the rows that failed or finished within the last hour are listed again.

Processing can be canceled while a file waits or is processed, except for jobs that assemble or ingest audio, join merged recordings, or fetch a meeting bot recording: the recording's audio does not exist until those jobs finish, so no Cancel is offered for them.

- A file that waits is removed from the queue at once.
- A file in processing is stopped at the next safe point: between two parts of a long recording, at the next status check of the transcription service, or before the next request to the language model. A request that is already under way is finished first and its result is discarded. Until then, "Canceling…" is shown as the stage of the row.
- A confirmation is requested only for a running first transcription, because no transcript of the recording exists yet.
- A recording that already had a transcript returns to its previous state: when a reprocess is canceled, the previous transcript, summary and events are restored.
- When the transcript of the current run is already stored and the cancel arrives during the title or the summary, the transcript is kept and the recording is completed without the missing step.
- After the cancel of a first transcription, the recording has the status Failed and the message "Processing was canceled." In place of the transcript, the notice "Processing canceled" is shown. The audio is kept. To start the transcription again, use [Reprocess](first-steps.md#reprocessing-options).
- No failure email and no webhook is sent for a canceled file.

An upload can be canceled while the file is sent. The request is aborted and nothing of the file is kept on the server. The upload of a recording made in Speakr is not canceled, because the audio exists only in the browser until the upload has finished.

### Notifications

Short messages about the result of an action are shown at the bottom center of the reading area, above the player. On a phone they are shown at the full width above the queue strip, the player and the tab bar, and under the top bar while a sheet is open.

![Notifications](../assets/images/screenshots/notifications.png)

| Type | Color | Shown for |
|---|---|---|
| Information | Blue | 3 seconds |
| Success | Green | 3 seconds |
| Warning | Amber | At least 8 seconds |
| Error | Red | Until it is closed |

The colors of the four types are the same in every theme and color scheme. On a message that is closed automatically, the remaining time is shown as a line along its bottom edge. The time is paused while the pointer or the keyboard focus is on the message. A message is closed with its close button or with Esc. When the same message is issued again while it is shown, a count such as "×2" is added and its time starts again. An action that belongs to a message, such as **Undo**, is offered as a button in the message.

## Recording Live Audio

The **New recording** dialog has **Upload files** and **Record** tabs, plus a **Record a meeting** tab when the meeting bot is on for you; the Record tab is hidden when microphone recording is disabled. The tab that was used last is opened the next time. On the **Record** tab, choose the source (**Microphone**, **System audio** or **Microphone + system**) and press **Start recording**. The source is remembered as well. Where the browser can only capture tab audio on the detected platform (see the [platform matrix](#platform-support-matrix) below), a note under the source control links to the help guide. In browsers without display audio capture, the two system sources are disabled.

![Recording Options](../assets/images/screenshots/recording-single-source.png)

### Microphone Recording

Captures audio from your selected microphone. Perfect for in-person meetings, personal voice notes, and interviews. The browser will prompt for microphone permission the first time. By default Speakr uses your operating system's default input; pick a specific device under **Primary input** (described below) if you want a USB headset, a virtual audio device, or a Pulse monitor source instead.

### System Audio Recording

Captures audio playing through your computer (or a specific browser tab) via the browser's screen-share API. Ideal for recording online meetings when you're primarily listening, webinars, online presentations, podcasts, or any audio playing locally. When you press **Start recording**, the browser shows its share dialog — pick **Entire Screen**, a **Window**, or a **Tab**, then tick the **Share system audio** / **Share tab audio** checkbox in the dialog. The checkbox is the critical step; without it the recording will be silent.

### Combined Recording (Microphone + System)

Records both your microphone AND system audio simultaneously, mixed into a single synchronized track. The recommended mode for online meetings where you're an active participant — it captures both sides of the conversation. Same share dialog as System Audio Recording, with the same Share system audio checkbox requirement.

### Recording the Video Too (optional)

When the server has video retention enabled (`VIDEO_RETENTION=true`), an **Also record video** checkbox appears under the source control when one of the two display-capture sources is selected. With it ticked, Speakr keeps the shared tab, window, or screen as a video recording alongside the audio — useful for capturing screen shares in meetings without a separate screen recorder.

- The recording view shows a live preview of the captured surface while recording, and the finished recording plays back with the docked video player (the same one used for uploaded video files).
- Transcription always uses only the audio track; the video changes nothing about transcripts, summaries, or chat.
- Video capture follows the same platform rules as system audio: whatever surface your browser lets you share (and deliver audio from) is what gets recorded. The choice persists across sessions.
- Screen video is captured at a capped bitrate (2500 kbps by default, admin-tunable via `RECORDING_VIDEO_KBPS`), so an hour of capture is roughly 1 GB. Long video recordings work best with [server-side recording sessions](../admin-guide/recording-sessions.md) enabled.

## Platform Support Matrix

The browser's `getDisplayMedia` API gates what system-audio capture modes actually work. Speakr detects your OS and browser and shows platform-aware hints inline, but the matrix is summarized here:

| Browser | OS | Tab audio | Window audio | Full system audio |
|---|---|---|---|---|
| Chrome / Edge | Windows / ChromeOS | ✅ | ✅ | ✅ via "Share system audio" checkbox |
| Chrome / Edge | macOS | ✅ (only when sharing a tab) | ❌ | ❌ — needs a virtual audio device |
| Chrome / Edge | Linux | ✅ (only when sharing a tab) | ❌ | ❌ — needs a Pulse monitor source |
| Firefox | any OS | ❌ | ❌ | ❌ — no audio via getDisplayMedia |
| Safari | any OS | ❌ | ❌ | ❌ — no audio via getDisplayMedia |

If you click System audio or Mic + System on a platform where capture won't deliver an audio track, Speakr opens a per-OS help guide automatically. The guide tabs are described below.

## Per-OS Setup for System Audio

### macOS

macOS doesn't let any browser capture system audio directly — the OS treats audio capture as a privileged operation that browsers (sandboxed apps) can't request. There are two paths:

**Option A. Tab audio (no install).** Play the source content in a Chrome tab (YouTube, Zoom web, meeting URL, etc.), click **System audio** in Speakr, pick that tab in the share dialog, tick **Share tab audio**. Works only for content playing inside a browser tab — native app audio (Slack desktop, native Zoom client, etc.) won't be captured.

**Option B. Virtual audio device (recommended for native app audio).** Install [BlackHole 2ch](https://existential.audio/blackhole/) (free; installer signs cleanly with no kernel-extension prompts). Open **Audio MIDI Setup**, create a **Multi-Output Device** containing your speakers + BlackHole, and set this as your system output. In Speakr, click **Microphone** and pick **BlackHole 2ch** as the input. Once set up, system audio captures continuously regardless of which tab or window is active. Alternative paid tools: [Loopback](https://rogueamoeba.com/loopback/) (Rogue Amoeba) is the most polished UX.

### Windows

Chrome and Edge on Windows are the easiest path — system-wide capture works out of the box:

1. Click **System audio** or **Mic + System** in Speakr
2. Pick **Entire Screen** in the share dialog
3. Tick **Share system audio** (bottom-left of the dialog)
4. Click **Share**

Per-window capture is also available: pick **Window** instead of Entire Screen, choose the specific app, tick **Share window audio**. Useful for meeting recordings without your own keyboard/typing noise.

If you hit "no audio track" errors with specific apps (Spotify desktop, DRM-protected video sometimes suppress system-audio capture), the standard workaround is a virtual cable like [VB-Audio Cable](https://vb-audio.com/Cable/).

### Linux

Linux has three distinct paths. Pick the one that matches what you want to capture:

**Option A. Tab audio (no setup).** Play the source content in a Chrome tab, click **System audio**, pick the tab in the share dialog, tick **Share tab audio**. Note: this won't show up in pavucontrol. Chrome captures tab audio internally and never routes through PulseAudio, so the Recording tab will say "No application is currently recording audio." That's normal — Speakr's meter is the source of truth. Only captures audio playing inside a browser tab; native apps (Slack, Spotify desktop, Discord) won't be picked up.

**Option B. Switch source in pavucontrol mid-recording.** Quick but limited — captures system audio at the cost of your mic input. Useful only when you want to record what's playing through your headphones / speakers without your own voice. Click **Microphone** in Speakr, open `pavucontrol` → **Recording** tab, change Speakr's capture source from your mic to **Monitor of &lt;your output&gt;**.

**Option C. Expose a virtual source so Chrome will list it (recommended).** Chrome on Linux deliberately filters "Monitor of …" sources out of the input device list it exposes to web apps — that's why Speakr's input-device picker doesn't show them even though pavucontrol does. The fix is to wrap a monitor source in a regular virtual source that Chrome doesn't filter. Once you do this, the new source appears in Speakr's picker and you can use it as either the primary input OR as a "Also mix in" alongside your real mic.

Find your output sink name (the part before `.monitor`):

```bash
pactl list short sinks
```

Then wrap its monitor as a virtual source Chrome will list:

```bash
pactl load-module module-virtual-source \
    source_name=speakr_loopback \
    master=<sink_name>.monitor
```

Reload Speakr's input-device picker — you'll now see `speakr_loopback` in the dropdown. Pick it as **"Also mix in"** alongside your real mic and you'll capture both. To persist across reboots, add the `load-module` line (without `pactl`) to `~/.config/pulse/default.pa`.

**PipeWire (newer distros).** Same idea — wrap the monitor in a virtual source so Chrome doesn't filter it. Use `pw-loopback`:

```bash
pw-loopback \
  --capture-props='node.target=<sink>.monitor' \
  --playback-props='media.class=Audio/Source node.name=speakr_loopback'
```

Or use `qpwgraph` / `helvum` to wire it visually.

## Input Device Picker & Multi-Input Recording

The **Record** tab shows the **Primary input** select for the two microphone sources. **More input settings** beneath it holds the second input and the audio processing switch. Rows that the selected source does not use stay in place and are dimmed, so the dialog keeps its height when the source changes:

![Input device picker](../assets/images/screenshots/recording-input-device-picker.png)

- **Primary input** — defaults to your OS's default microphone. Pick a specific input here if you want a USB headset, wireless receiver, audio interface, BlackHole, VB-Cable, or a Pulse / PipeWire monitor source as your primary capture device. Virtual / monitor entries are badged. The primary selection is used by both **Microphone** and **Mic + System** recording.
- **Also mix in (optional)** (under **More input settings**) — pick a second input device and Speakr will capture both streams in parallel and mix them via Web Audio into one MediaRecorder track. This is the canonical solution for **capturing both sides of a meeting** on macOS or Linux where the browser can't capture full system audio natively — set your real mic as Primary, set BlackHole / `speakr_loopback` / VB-Cable as the secondary, and one recording captures your voice plus the remote participants.

Opening **New recording** does not request microphone permission. Device labels are normally blank until permission is granted. You can click **Request microphone permission** on the **Record** tab, or press **Start recording** and respond to the browser's normal permission prompt.

On mobile, after permission is granted, Speakr checks the labeled inputs. If a likely separate physical microphone is available and you have not already selected one, an **Another microphone is available** notice appears above **Primary input** before recording starts. Choose the input and press **Start recording** again, or keep the system default. When only the built-in/default microphone is present, recording starts immediately with no extra Speakr prompt. Detection is deliberately conservative: it only triggers on devices whose labels clearly indicate an external input (USB receivers, wireless and headset microphones, webcams, audio interfaces), so a device the browser exposes without a recognisable label starts no prompt — you can still select it manually from the picker. The prompt also never appears when a recording is being resumed after an interruption; a continued session always keeps its original input.

![Mobile external microphone choice](../assets/images/screenshots/recording-external-microphone-mobile.png)

Desktop browsers already provide their own microphone chooser, so Speakr does not automatically open a second selection step there. The **Primary input** select remains available for an explicit device choice or multi-input mixing, and any microphone chosen in the browser's permission dialog remains active unless you deliberately override it in Speakr.

Automatic mobile detection is deliberately conservative. If your browser hides labels or grouping metadata, select the device under **Primary input** manually. Speakr refreshes the list when the browser reports a device change and again when recording starts. A previously selected device that has been disconnected falls back to the system default with a warning.

**Persistence**: the primary + secondary device choices are saved in `localStorage` so you configure them once and they survive across sessions. Choosing to keep the default when Speakr offers another microphone is remembered only for the current browser session and is reconsidered when the candidate device set changes.

### Disable echo cancellation, noise suppression & auto-gain

A checkbox under **More input settings** disables Chrome's default audio processing trio:

```
[ ] Disable echo cancellation, noise suppression & auto-gain
    — enable when you're routing system audio in through a monitor source
      or virtual audio device. Leave off for normal microphone recording.
```

Why this matters: Chrome's `noiseSuppression` algorithm is tuned for human voice next to a microphone. When you route sustained speech or music through a monitor source / virtual audio device, the algorithm classifies the sustained audio as noise and gates the stream to silence about a second in. Turning the processing off is necessary for monitor-source capture to actually produce audio. The choice persists in `localStorage`.

For a normal microphone recording (mic in front of your face, in a quiet room), leave this off — Chrome's processing meaningfully improves audibility.

## Privacy Notes for Virtual Audio Devices

Once you install BlackHole / Loopback on macOS, VB-Cable / Voicemeeter / Stereo Mix on Windows, or load `speakr_loopback` (or any virtual source) on Linux, that device shows up in `navigator.mediaDevices.enumerateDevices()` alongside your real microphone. **Any site you've granted mic permission to can pick that device and capture whatever audio is flowing through it**, under the same recording indicator the browser shows for normal mic capture — not the "screen sharing" indicator.

Per-OS specifics:

- **macOS (BlackHole / Loopback)** — The device is a permanently installed audio driver. The risk is active only while system audio is actually routed through it, i.e. while your output is set to the Multi-Output Device. When you're not recording, switch the system output back to your normal speakers so nothing flows through BlackHole.
- **Windows (VB-Cable, Voicemeeter, Stereo Mix)** — Same pattern. The risk is active while audio is routed through the cable. Native "Share system audio" via the share dialog has no comparable exposure because nothing is routed through a virtual mic.
- **Linux (`speakr_loopback`)** — Chrome's filtering of "Monitor of …" sources is a deliberate privacy protection. The `module-virtual-source` wrap explicitly undoes that protection. Unlike macOS / Windows the device is a runtime module you can `pactl unload-module` at will.

**Mitigations (apply on every OS):**

- **Route through the virtual device only while recording.** On macOS, switch the system output back to your speakers after. On Windows, stop routing through the cable. On Linux, `pactl unload-module module-virtual-source` after recording (or simply don't add the `load-module` line to `default.pa`).
- **Audit your mic permissions** at `chrome://settings/content/microphone` and remove any site that doesn't strictly need it.
- **Use a less obvious device name** where you can choose one (e.g. `aux_in` instead of `speakr_loopback`). Doesn't stop a determined enumerator but raises the bar.

**Where the audio ends up**: Captured audio goes to your Speakr server (self-hosted by you) and then to whichever ASR endpoint you've configured. If you're running a local Whisper / self-hosted ASR, audio never leaves your network. If your ASR is OpenAI or another cloud provider, audio gets sent there.

## During Recording - Live Interface

Once you start recording, the interface transforms to show the active recording session:

![Live Recording Interface](../assets/images/screenshots/recording-dual-source.png)

### Real-Time Audio Monitoring

The recording interface displays live audio visualizers for each active input source. When recording from your microphone, you'll see a real-time waveform showing your voice levels. For system audio recording, a separate visualizer displays the computer audio levels. These visualizers help you confirm that audio is being captured properly and at appropriate levels.

When a source records no sound for 10 seconds, a warning with the name of the source is shown under the visualizers, for example "No sound from the microphone for 10 seconds. Check the input device." With both sources, only the silent one is named. The warning is removed when sound returns, and the count starts again after a pause.

A prominent timer at the top shows the elapsed recording time in minutes and seconds, updating in real-time. Below the timer, you'll see an estimate of the file size based on the current recording duration and quality settings. This helps you stay aware of how much storage space your recording will require.

### Live Note-Taking with Markdown

One of Speakr's most powerful features is the ability to take structured notes while recording. The note-taking area appears below the audio visualizers and supports full markdown formatting.

![Live note-taking](../assets/images/screenshots/recording-live-notes.png)

The markdown editor includes a formatting toolbar with buttons for common formatting options like bold, italic, headers, quotes, lists, and links. You can also type markdown syntax directly if you prefer. The editor supports all standard markdown elements, allowing you to create well-structured notes that complement your recording.

Your notes are saved automatically and will be associated with the recording. They appear in the Notes tab when viewing the recording later and are fully searchable alongside the transcription. This makes it easy to capture important context, decisions, or action items that might not be explicitly stated in the audio.

Common use cases for live notes include capturing action items and deadlines during meetings, noting important timestamps for later reference, recording participant names and roles, documenting decisions and their rationale, and adding context that might not be clear from the audio alone.

### Live Text

When an administrator has enabled [live text](../admin-guide/system-settings.md#live-text), a draft of the spoken text is shown next to the notes while you record. The first text is shown after about 10 to 20 seconds of speech.

- Select the plus button of a line to copy the line with its time into the notes.
- Scroll up to read earlier text. Select **Latest text** to return to the newest line.
- Select **Hide** to turn live text off. No sound is sent for live text while the panel is hidden. The choice is saved in the browser.
- On a phone, switch between **Notes**, **Live text** and **Ambrose** at the top. The newest words are also shown under the notes.

**Speakers.** When the transcription service returns voice embeddings, the lines are labeled Speaker 1, Speaker 2 and so on. The name of a saved speaker is shown when automatic speaker labeling is turned on in your account and the voice matches a saved profile. A few seconds of clear speech are required for a match. After a match, the name is also shown on the earlier lines of this speaker. The labels are provisional: a short turn is often assigned to the person who spoke before or after.

**Ambrose.** Select **Ambrose** next to **Live text** to ask about what was said so far, for example "What did they say about the deadline?". The answer is based on the live text and your notes. Select a source to open the matching line. To start again, clear the chat with the eraser button. The chat is also deleted when the recording is uploaded or discarded.

After the upload, the recording is transcribed in full as usual, and the draft is deleted. An administrator can choose to [use the live text as the transcript](../admin-guide/system-settings.md#live-text-as-the-transcript) instead. Only missing parts are then transcribed after the upload. Copied lines stay in the notes. The recording is not affected by problems with live text.

## Finalizing Your Recording

After stopping a recording or dropping a file, the dialog stays open so you can review and configure before committing. The **Upload files** tab has three regions:

**1. File picker / queue.** The drag-and-drop file area at the top, plus the queued files list. Each queued file shows its **name**, **size**, and **duration** (probed asynchronously from the container header so it appears within a fraction of a second — no full payload read). Video files get a sky-blue video glyph instead of the audio one so you can tell which files in the queue are video at a glance. Dropping or choosing files switches the dialog to this tab.

**2. Options.** Two sections are always visible. **Organization** has the folder and the tags: the last entry of the folder list is **New folder**, and the tags field is a search field in which selected tags appear, typing narrows the list, and the last row of the list creates a tag. **Transcription** has the language, the speakers and, where more than one is offered, the model. The group **Transcription hints** beneath them holds the initial prompt and the hotwords; a saved template chosen in its first row fills both fields. With more than one file queued, a note above the sections reads **Options for all files**.

**3. Sticky modal footer.** Cancel on the left, the action of the active tab on the right. On **Upload files**, the Upload button is disabled until at least one file is queued, then shows "Upload N files", and **Upload & add more** appears beside it. On **Record**, the button is **Start recording**.

**Last-used defaults auto-restore**: after every successful upload, your form choices (tag IDs, folder, language, min/max speakers) are memo-ed to `localStorage`. The next time you add a file to the queue, those values restore automatically — only filling slots you haven't already set this session. Change or clear them in the Options grid if you want different ones this time.

### Adding Tags

The tag system is one of Speakr's most powerful organizational features. The upload options panel shows its **Organization** and **Transcription** sections directly, with the tag picker in the Organization section. Tags appear as colored pills that you can select to categorize your recording. You can apply multiple tags to a single recording, making it easy to cross-reference content across different categories.

![Tag Selection and Stacking](../assets/images/screenshots/upload-tag-stacking.png)

It's important to select relevant tags before uploading your file so that the appropriate summary prompts are applied during summarization. Each tag can have custom AI prompts associated with it, which influence how the summary is generated. For example, a "Meeting" tag might focus the summary on action items and decisions, while a "Lecture" tag might emphasize key concepts and learning points.

**Intelligent Prompt Stacking:** When you select multiple tags, their associated prompts are concatenated in the order you select them, allowing for intelligent stacking of instructions. This powerful feature lets you combine general and specific prompts. For instance, you might have a standard "Meetings" tag with general meeting instructions, then add a project, client, or situation specific tag that adds additional context and instructions for the summarization. The AI will apply both sets of instructions by concatenating general meeting requirements with the specific modifications. This allows you to create sophisticated summarization rules without having to create a separate tag for every possible combination. To create and manage tags with custom prompts, see [Tag Management in Account Settings](settings.md#tag-management-tab).

As shown in the interface, if you add tags that include summarization instructions, you will get an indication of this in the UI. The order matters - select your primary tag first, then add modifying tags to layer additional instructions. Tags are also searchable and filterable in the main view, making it easy to find related recordings later.

### Advanced ASR Options

In the upload dialog, the Transcription section shows the language, the minimum and maximum number of expected speakers, and the transcription model directly; only the **Transcription hints** group (saved prompt templates, initial prompt, and hotwords) is collapsible. (The recorder and reprocess dialogs group the same controls under "Advanced ASR options".) Here you can specify the transcription language if your content is not in English, set the minimum and maximum number of expected speakers for better diarization accuracy, and configure other ASR-specific settings based on your setup.

These settings are particularly useful for meetings with known participants, as setting accurate speaker counts improves the AI's ability to separate different voices in the transcription.

#### Custom Vocabulary (Hotwords)

The **Hotwords** field lets you provide a comma-separated list of words or phrases that the transcription engine should prioritize. This is especially useful for domain-specific terminology, brand names, acronyms, or proper nouns that the model might otherwise misspell or miss entirely. For example, entering `Speakr, CTranslate2, PyAnnote` helps the engine correctly recognize these terms in your audio.

#### Initial Prompt

The **Initial prompt** field provides context to the transcription engine about what the recording contains. Think of it as a brief description that steers the model's expectations. For example: "This is a meeting about AI-powered audio transcription tools." This helps the model make better word choices when the audio is ambiguous.

Both fields follow a precedence hierarchy: values you set in the upload form override tag defaults, which override folder defaults, which override your personal defaults in [account settings](settings.md#prompt-options-tab). If you regularly transcribe similar content, set your defaults at the tag or user level so you don't have to enter them every time.

The same fields, along with the saved-template picker, are also available in the in-app recorder: after stopping a recording, expand **Upload settings**, then **Advanced ASR options**. Values set there travel with the recording through every upload path, including crash recovery and incognito processing.

#### Transcription Model

When your administrator has marked at least one model in the **Transcription models** section of the admin settings as visible to users, the upload form gains a **Transcription model** dropdown that lets you pick the model used for this recording. Each entry names a provider and a model, so the choice can switch between, for example, a hosted OpenAI model and a self-hosted WhisperX service. The first option, the default, uses whichever model the resolved tag, folder, or administrator default specifies. With no visible model, the dropdown is hidden and every recording uses the default.

Like hotwords and initial prompt, the resolved model follows the precedence chain: per-upload selection beats tag default beats folder default beats the admin default. This is useful when you want to use a higher-quality model for an important recording without changing your defaults, or to fall back to a faster model for a quick transcript.

#### Prompt Variables

If a selected tag, folder, or your account default summary prompt contains `{{name}}` placeholders (for example `{{agenda}}` or `{{location}}`), the upload form shows a **Prompt variables** panel under the tag picker with one input per placeholder. Values entered here are stored on the recording and substituted into the summary prompt at summarisation time. See the [Prompt Variables guide](settings.md#prompt-variables) for the full feature.

### Final Actions

The sticky modal footer holds **Cancel** (dismisses without uploading) and **Upload N files** (begins transcription immediately with your selected settings). The recording appears in your library with a processing indicator while transcription runs in the background. If you started a recording from inside the modal and the upload completes, Speakr auto-navigates to the new recording's detail view; bulk drag-drop uploads of multiple files leave you on whatever you were viewing.

### Joining Several Files into One Recording

A recorder or phone often splits a long meeting into several files. When two or more files are in the upload list, a switch above the list offers **Separate recordings** (the default, one recording per file) or **One recording**. With **One recording** selected:

- The files are numbered in the order they are joined. Speakr sorts them by each file's modified time, then by name with numbers compared as numbers, so `part2` comes before `part10`. Drag a file, or use its up and down arrows, to change the order.
- The total length is shown once every file's duration is known, and an optional title field names the joined recording. Left blank, the title is generated as for any upload.
- The upload button reads **Upload and join N files**. Folder, tags, language, speaker counts, hotwords and prompt variables apply to the joined recording.

Each file is uploaded and checked as usual. Once the last one arrives, Speakr joins the audio in order and transcribes the result once, so you get one continuous transcript and summary without transcribing the pieces separately. The meeting date is the earliest of the files' dates. As with merging, if any file is a video, the joined recording keeps the audio only. If one file fails to upload, the others are discarded and a message names the file, so you can add the files again and retry. Up to 20 files can be joined, and joining is not available in incognito mode.

If incognito mode is enabled at the server, a toggle in the upload modal lets you process recordings without saving them to your account. Incognito uploads accept one file at a time. In-app recordings made with incognito on are captured entirely in the browser — even when server-side chunk streaming is enabled, no audio reaches the server until you explicitly process the recording — so the 200 MB in-browser recording cap applies to them.

### Mobile Upload Experience

On phones the modal becomes a **bottom sheet** that slides up from the bottom of the viewport instead of a centered card. The sheet:

- Takes the full viewport width with rounded top corners only
- Carries a small drag-handle bar at the top as a draggability affordance
- Can be **dragged down to dismiss** — pull the header down past 120 px (or 25 % of viewport height) and the sheet animates fully off-screen
- Has a sticky Cancel / Upload footer that sits right above the thumb's natural rest position

The tabs, the source control and the options behave identically on mobile and desktop. On narrow screens the three sources are stacked and the options take one column.

## Crash Recovery (v0.6.2+)

!!! success "Automatic Crash Recovery"
    Speakr now automatically saves your in-progress recordings to browser storage every 5 seconds. If your browser crashes, tab closes accidentally, or your computer restarts unexpectedly during a recording, you won't lose your work.

When you return to Speakr after a crash, you'll see a recovery modal offering to restore your interrupted recording:

**What Gets Recovered:**

- All recorded audio up to the point of interruption
- Recording mode (microphone, system audio, or combined)
- Any notes you had entered
- Selected tags and settings
- Exact timestamp when recording started

**How Recovery Works:**

1. When you return to Speakr after a crash, a modal automatically appears
2. Review the recording details (duration, size, timestamp)
3. Click "Restore Recording" to continue where you left off, or "Discard" to start fresh
4. Recovered recordings appear in the finalization screen ready for processing

**Limitations:**

- Recovery data is stored in your browser's IndexedDB storage (per-browser, per-device)
- Clearing browser data will delete recovery information
- Recording chunks are saved every 5 seconds, so up to 5 seconds of audio may be lost

This feature provides peace of mind for long recordings - you can now record multi-hour sessions without fear of losing everything if something goes wrong.

### Uploads Without a Connection

When the connection or the server is down at the moment a recording is uploaded, the recording is kept in the browser and uploaded once the connection is back: when the browser reports a connection, and at the next start of Speakr. It is uploaded once. The copy kept for crash recovery is removed when the recording is saved for its upload, so no recovery is offered for it at the next start.

When the upload's first request reached the server but its answer was lost, the next attempt is answered with the recording the server already stored, within 24 hours.

### Uploads When the Storage Is Full

When your account has a storage quota, a recording made in the app can be refused at the end because it does not fit. This happens when the recording was not streamed to the server while it was made, and for recordings made on the offline recorder page. The recording is kept in the browser until there is room. Its row in the processing queue stays under **Failed** with the message "Storage full" and the numbers: the space used, the quota, the size of the recording, and how much to free.

- Delete recordings to make room. After a deletion, of one recording or several, the recording is uploaded again. If it still does not fit, the message shows the new numbers.
- **Upload again** sends it at once.
- **Save to Downloads** saves the audio file to the Downloads folder and removes the copy kept in the browser.

The recording is also uploaded again at the next start of Speakr. A refusal for storage is not counted as a failed attempt, and the recording is never moved to the Downloads folder without your choice.

With no connection when Speakr is opened, the offline recorder is shown: a page with a **Record** button. Its recordings are uploaded in the same way. See [Without a Connection](pwa.md#without-a-connection).

### Server-Side Recording Sessions (long recordings)

If your administrator has enabled **server-side recording sessions**, in-app recordings stream their audio chunks to the server as you record, instead of buffering everything in your browser's memory. This unlocks two things:

- **Multi-hour recordings** — recordings are no longer limited by available browser RAM, so you can capture sessions that run for hours (up to a ceiling set by your administrator, 8 hours by default).
- **Resume after reload** — because the audio lives on the server, you can reload the page mid-recording and pick the session back up rather than losing it.

This is an opt-in feature that is off by default. If you don't see it, ask your administrator to enable it. See [Recording Sessions](../admin-guide/recording-sessions.md) in the admin guide for setup details.

## Merging Recordings

When a call drops or a meeting freezes, you can end up with two separate recordings of what was really one session. Merging combines several recordings, in the order you choose, into a single new recording that is transcribed, diarized, and summarized from scratch — so you get one continuous transcript and summary instead of several partial ones. The audio is combined; if any source is a video, the merged recording keeps the audio only.

If the pieces are still files on your computer, join them while uploading instead (see [Joining Several Files into One Recording](#joining-several-files-into-one-recording)): the upload transcribes them once, where merging transcribes each recording first and then the merged one. There are two ways to start a merge of existing recordings:

- **From the sidebar.** Use the "select multiple" button, tick two or more recordings, and choose **Merge**. A dialog opens where you can reorder the sources with the up and down arrows, add more recordings from a searchable list, set a title, and optionally delete the originals once the merged recording is created.
- **From the recording view.** After you finish an in-app recording, the **Upload recording & notes** button has a small arrow on its right edge. Its menu offers **Merge with an existing recording**, which lets you append the recording you just made onto one or more existing recordings — the common case being an interrupted recording you had to restart. The new recording is added to the end by default, since it continues the earlier one.

A merge takes at most 20 recordings. Deleting the originals, and keeping them without their audio, are offered only when you may delete recordings (an administrator can turn deletion off for users).

The merged recording is checked against your storage quota before anything is stored, counting only the net growth over the source audio the merge frees when you delete the originals or keep them without their audio. If the merge would exceed your quota, nothing is stored and the sources keep their audio. When the problem is only that keeping the originals with their audio would not fit, the dialog stays open with a storage notice and keeping the originals without their audio preselected, so you can confirm at once.

When the originals are deleted, their [files](transcripts.md#files) are moved to the merged recording. The dialog says so before you confirm, when one of the selected recordings has a file. Originals that are kept, with or without their audio, keep their files.

Because notes cannot be meaningfully combined, when more than one source has notes the dialog asks which recording's notes to keep (or to keep none). That same recording's prompt-template variables carry over as well, so the merged summary uses the intended context. **Participants and tags are combined from all sources**, and folder membership follows the first recording in the order. When you revoked a group member's access to one of the recordings, or turned off their editing, the group tags and the group folder of the merged recording give that person no more than that.

## Best Practices for Quality Recordings

### Mobile Recording Considerations

!!! danger "Keep App Visible on Mobile Devices"
    **Critical Limitation**: Mobile browsers (Chrome, Safari, etc.) will **pause audio recording** when you minimize the app or lock your screen. This is a fundamental browser limitation that cannot be overcome.

    **To record successfully on mobile:**
    - **Keep Speakr visible** in the foreground at all times
    - **Don't minimize** the window or switch to other apps
    - **Don't lock** your screen during recording
    - Wake Lock will **prevent screen from auto-sleeping** while app is visible

    **For long meetings on mobile:**
    1. **Option 1**: Keep Speakr open and visible (wake lock prevents screen sleep)
    2. **Option 2**: Use your phone's native voice recorder app, then upload the file to Speakr when done

    **Desktop browsers don't have this limitation** - recording continues even when minimized.

**Installing as a PWA** - For the best mobile experience, install Speakr as a Progressive Web App. This provides:

- Wake Lock API to prevent screen from auto-sleeping while recording
- Faster load times: the application files are kept in the browser
- Native app-like experience

See the [PWA Guide](pwa.md) for installation instructions and important limitations.

**External microphones on Android:** Current Chromium-based browsers can expose class-compliant USB-C receivers and other external inputs through the normal microphone device list. Speakr can select only devices the browser exposes; it cannot force Android to route unsupported hardware. Device labels and `groupId` metadata vary by browser, `devicechange` may not fire on every phone, and device IDs can change after permissions or browser data are reset. If automatic detection does not appear, reconnect the receiver, grant microphone permission, and check **Input devices** manually. Verify the actual recorded source with a short test recording rather than relying only on the displayed device name.

### Optimizing Audio Quality

The quality of your transcription starts with the quality of your recording. When using a microphone, find a quiet space with minimal echo and background noise. Soft furnishings and carpeted rooms generally provide better acoustics than empty rooms with hard surfaces. Position your microphone consistently, about 6-12 inches from your mouth, and speak at a steady volume.

**Important Note for Phone Recordings:** Many smartphones have aggressive noise cancellation algorithms designed to enhance single-speaker calls. When recording meetings or conversations with multiple speakers using a phone's microphone, these noise cancellation features may incorrectly identify other speakers as background noise and filter them out. This can result in muffled or missing audio from speakers who are farther from the phone. This is not a limitation of Speakr but rather how modern phones process audio. For multi-speaker recordings, consider using an external microphone without noise cancellation or positioning the phone equidistant from all speakers.

For system audio recording, close unnecessary applications that might produce notification sounds or background audio. If you're recording an online call or web meeting, ensure you have a stable internet connection to avoid audio dropouts. Using wired internet instead of WiFi can improve stability for important recordings.

When recording both microphone and system audio, use headphones to prevent echo and feedback. This ensures that the system audio doesn't get picked up by your microphone, which would create a confusing double recording.

### Effective Organization from the Start

Develop a consistent approach to naming and tagging your recordings. Include key information in titles such as the meeting type, main topic, or project name. If the original meeting date is different from the upload date, make sure you update the meeting date on upload, making chronological sorting easier.

Apply tags before or immediately after recording while the context is fresh in your mind. Consider creating a standard set of tags for different types of content like meetings, lectures, interviews, or personal notes. If your organization uses specific project codes or client names, incorporate these into your tagging system.

Take advantage of the live note-taking feature to capture information that might not be clear from audio alone. Note participant names at the beginning of meetings, mark important timestamps when key decisions are made, and document any visual information that was shared but won't be captured in the audio.


## Browser Configuration for Local Deployments

### System Audio Recording Requirements

System audio recording requires specific browser support and configuration. The feature works best in Chrome and other Chromium-based browsers like Edge or Brave. Firefox has limited support, and Safari currently doesn't support system audio recording at all.

For production deployments using HTTPS, audio recording works without additional configuration. However, if you're accessing Speakr over HTTP (except for localhost), you'll need to configure your browser to allow audio recording on insecure connections.

### Chrome Configuration for HTTP Access

If you're accessing Speakr over HTTP (not localhost), Chrome will block audio recording by default. To enable it:

1. Open Chrome and navigate to `chrome://flags`
2. Search for "Insecure origins treated as secure"
3. In the text field, enter your Speakr URL (e.g., `http://192.168.1.100:8899`)
4. Set the dropdown to "Enabled"
5. Click "Relaunch" to restart Chrome with the new settings

This configuration tells Chrome to treat your specific HTTP URL as if it were secure, enabling all audio recording features.

### Firefox Configuration for HTTP Access

Firefox requires a different approach to enable microphone access on HTTP sites:

1. Open Firefox and navigate to `about:config`
2. Click "Accept the Risk and Continue" when warned
3. Search for `media.devices.insecure.enabled`
4. Double-click the setting to change it from `false` to `true`
5. Restart Firefox for the change to take effect

Note that even with this setting, Firefox's system audio capture may not work reliably. For system audio recording, Chrome is strongly recommended.

### Security Considerations

These browser configurations reduce security and should only be used for local development or trusted internal networks. For production deployments, always use HTTPS with proper SSL certificates. This ensures all browser features work correctly and maintains security for your users.

### Common Issues and Solutions

If your microphone isn't detected, first check that your browser has permission to access it. Click the padlock or information icon in the address bar and ensure microphone access is allowed. Verify your microphone is properly connected and selected as the default input device in your system settings. If problems persist, try using a different browser or restarting your current browser.

When system audio recording isn't working, the most common issue is forgetting to check the "Also share system audio" checkbox when selecting what to share. This checkbox appears at the bottom of the screen/tab selection dialog and must be enabled. Make sure you're selecting either the entire screen or a browser tab. On Windows and ChromeOS (in Chrome or Edge) an individual application window can be selected instead, as application-window audio sharing is supported there.

On Windows, system audio cannot be recorded with the usual method while some headsets are in surround mode. The message "System audio couldn't be started" is then shown. Start the recording again. In Chrome and Edge, a different recording method is then used until the page is reloaded. Calls in the Microsoft Teams desktop app are not recorded with this method. To record such a call, turn off the surround mode of the headset.

If you're on a locally hosted instance and can't record audio, check whether you're accessing Speakr via HTTP. Browsers block audio recording on insecure connections for security reasons. Either set up HTTPS with a reverse proxy or configure your browser using the instructions above to allow audio recording on your specific HTTP URL.

If a recording stops unexpectedly, check your available disk space as browsers have limits on local storage. Ensure your internet connection is stable, especially if you have auto-save features enabled. Check the browser's developer console (F12) for any error messages that might indicate the problem.

For poor audio quality issues, start by checking your microphone placement and gain settings. External USB microphones often provide better quality than built-in laptop microphones. Reduce background noise by closing windows, turning off fans, and muting other devices. If recording system audio, ensure the source audio quality is good, as Speakr can't improve poor source audio.

## Moving Forward

Now that you understand how to create and upload recordings, you're ready to explore how to work with transcriptions and leverage Speakr's AI-powered features for summarization and chat.

---

Next: [Working with Transcriptions](transcripts.md) →