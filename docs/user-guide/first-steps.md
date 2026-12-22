# Main View

The Speakr main view is where you'll spend most of your time. It's designed as a three-panel interface that makes it easy to navigate your recordings, review transcriptions, and interact with your content. Understanding each component will help you work more efficiently with your audio recordings.

![Main View Interface](../assets/images/screenshots/main-view.png)

## Understanding the Interface Layout

The main view is organized into three distinct sections that work together seamlessly. On the left, you have the recordings sidebar where all your audio files are listed and can be filtered. The center panel displays the full transcription of your selected recording. If your recording was processed with ASR and speaker diarization, you'll see speaker labels and can click any sentence to jump to that position in the audio. The right panel contains the AI-generated summary and your personal notes; chat with Ambrose opens in a floating panel. Below the header, a metadata strip shows the recording's folder and tag chips, participants, meeting date, and file facts.

## Top Navigation Bar

The header is a single adaptive bar — in list view it shows the Speakr logo and global controls; when you open a recording it consolidates to also show the recording title, the edit pen, regenerate-title button, status badge, and the row of recording action icons described below. On the right side, the **Ask Ambrose** button opens the library page, where you ask questions about all your recordings (formerly Inquire), the **+ New Recording** button opens the upload modal as an overlay (your current detail view stays visible behind), and the user menu button opens a menu with Account settings, Shared recordings, Admin and Group Management when available, Keyboard shortcuts, Help Center, the color scheme and dark-mode controls, and Sign out. Language preferences live in Account settings.

On a phone, an open recording shows only a back button, the title, the star, and a **More** button — the rest of the recording actions are in the sheet behind More. Search, new recording, and the user menu are on the list screen.

## Left Sidebar - Recording List and Filters

The left sidebar is your command center for organizing and finding recordings. At the top, you'll see a search bar that lets you quickly find recordings by title or content. Below that, the filter system helps you narrow down your recording list.

### Using Filters

![Filter Interface](../assets/images/screenshots/sidebar-filtering.png)

The filter system in Speakr is designed to be both powerful and intuitive. Click on "Active filters" to expand the filtering panel. You can filter by tags, which appear as colored pills that you can click to select or deselect. Under **Speakers**, the people you have named are listed; placeholders such as `SPEAKER_00` are never listed there. The date range filter offers convenient presets like "Today", "Yesterday", "This week", and "Last week", or you can set a custom date range using the date pickers. When filters are active, their count appears next to the filter label, and a clear button lets you reset all filters at once.

### Archiving Recordings

Archive a recording to take it out of the main list without deleting anything: click the archive icon next to the inbox and star icons at the top of an open recording, or select several recordings and use the archive button in the selection bar. The transcript, summary, notes, audio, tags and shares all stay. Search still finds archived recordings (they carry a small archive badge), and the **Archived** toggle below the search bar shows only archived recordings, where the same icon moves one back.

Archiving is personal, like inbox and star: archiving a recording someone shared with you hides it only from your list.

### Recording List

Below the filters, your recordings are displayed as cards showing essential information at a glance. Each recording card displays the title prominently, followed by metadata including the participants (if speaker diarization was used), the recording date, and the duration. Colored tag pills show which categories have been assigned to each recording. The small icons on the right indicate the recording's processing status, with different colors for completed, processing, or failed transcriptions.

## Center Panel - Transcription View

The center panel is where you'll read and interact with your transcription. This is the heart of Speakr, displaying the complete text of your recording.

### Transcription Display

![Transcription with speakers and summary](../assets/images/screenshots/main-view-player.png)

The transcription display varies depending on how your audio was processed. If you used a standard Whisper API endpoint, you'll see a simple continuous text transcription without speaker identification. The text flows as a single narrative, which works well for single-speaker recordings or when speaker identification isn't needed.

If you've used an ASR endpoint with speaker diarization enabled, each speaker's contributions are clearly labeled with colored tags like "SPEAKER_01", "SPEAKER_02", etc. These labels are color-coded to help you follow multi-person conversations visually. With **Show timestamps in simple view** turned on, each speaker turn also shows its start time next to the speaker name. Clicking on any sentence will automatically move the audio player to that exact position, making it easy to navigate through the recording.

### View Options

Above the transcription, several buttons control how the content is displayed. The Copy button lets you copy the entire transcription to your clipboard. The Edit button enables inline editing of the transcription if you need to make corrections.

If your recording was processed with speaker diarization, you'll also see a Simple/Bubble toggle that switches between a flowing text view and a conversation bubble format. This toggle is only available when speaker identification is present in the transcription.

## Recording Metadata Bar

Below the header, a metadata strip runs across the top of the detail view. From left to right it shows the folder and tag chips, participant names (if identified), the meeting date, and file facts such as size and duration; facts that do not fit collapse into a **More** popover. The recording title itself sits in the adaptive header above the strip. The action buttons sit in the global header alongside the title, in groups: inbox, star and archive; folder and tags; a **Reprocess** menu (transcription, summary, and reset for a stuck recording) and identify speakers; then share and a **⋯** menu with **Delete audio, keep transcript** and **Delete recording**. Deleting the audio keeps the transcript, summary and notes; for a video recording it deletes the video file.

## Right Rail Tabs (Desktop)

The right-rail carries two core tabs (Summary, Notes) plus a contextual Events tab and a fold that appear when applicable. Chat is not a tab: it opens in the floating Ambrose panel:

- **Stats** — A fold docked at the top or the bottom of the Summary tab (your Display setting chooses; the default is the bottom), closed until it is selected, with total length, speaker count, conversation turns, word count as four figures in one row, then a per-speaker table showing each speaker's speaking time, percentage of total audio, turn count, words, and words-per-minute. A trailing silence row shows how much of the recording was actually quiet. The fold only appears when the transcript has speaker diarisation with per-segment timestamps.
- **Events** — Extracted calendar events from the transcript when present, with export-to-ICS.

The tab bar carries an inline action toolbar on the right (copy / download / edit for Summary and Notes; export-to-calendar for Events) so per-tab actions are reachable without leaving the tab.

## Right Panel - Playback, Summary, Notes, and Chat

The right panel contains the Summary and Notes tabbed sections (plus Events when the recording has extracted events) that enhance your transcription with AI-powered features and personal annotations. Chat with Ambrose opens in a floating, dockable panel instead of a tab.

### Playback Controls

The audio player sits either above the transcript and right-panel split, just under the metadata strip, or as a persistent bar at the bottom of the detail view, depending on the player position preference in Account settings > Display. The play button starts and pauses playback, while the timeline shows your current position in the recording. You can click anywhere on the timeline to jump to that point. The speed control lets you adjust playback from 0.5x to 3x speed, which is particularly useful for quickly reviewing content or carefully analyzing specific sections.

If your recording has speaker diarization, clicking on any sentence in the transcription will automatically seek the audio player to that exact moment, providing seamless navigation through the recording.

### Summary Tab

The Summary tab displays an AI-generated overview of your recording. This summary captures the key points, decisions, and action items from your recording, saving you time when reviewing content. The summary is automatically generated after transcription completes but can be regenerated with different settings if needed.

### Notes Tab

The Notes tab is your personal workspace for adding context, thoughts, or follow-up items related to the recording. These notes are private to you and searchable, making them perfect for adding meeting outcomes, personal reminders, or additional context that wasn't captured in the recording. The notes support markdown formatting, allowing you to create lists, headers, and formatted text.

When the administrator has turned on attachments, the Notes tab also has the [files](transcripts.md#files) attached to the recording, such as slides or an agenda, in a **Files** fold docked at the top or the bottom of the Notes tab, per the same Display setting (the default is the bottom).

### Ambrose, the assistant

The round button at the bottom right of a recording opens Ambrose, Speakr's assistant (formerly "Chat with Transcription"). Ambrose can answer questions about this recording, such as "What were the main decisions?" or "What did John say about the budget?", and point you to the moment something was said. The scope chip in the panel header reads **This recording**. See [Working with Transcripts](transcripts.md#ask-ambrose-about-a-recording).

## Reprocessing Options

Speakr provides two types of reprocessing to update your recordings with improved settings or different parameters.

### Full Reprocessing

![Full Reprocessing Modal](../assets/images/screenshots/recording-reprocess.png)

Full reprocessing completely re-transcribes your audio file using the ASR endpoint. This is useful when you want to change speaker diarization settings or use a different transcription model. Access this by clicking the refresh icon in the metadata bar and selecting "Transcription Reprocessing". You can adjust the language setting, minimum and maximum speakers for diarization, and other ASR-specific options. Note that full reprocessing will overwrite any manual edits you've made to the transcription.

Speaker labels can refer to different people on a new run. When the transcript is replaced, Speakr removes that recording's previous voice samples and name assignments, including for recordings transcribed in chunks. Voice samples from other recordings stay in the profiles.

### Summary Reprocessing

![Summary Reprocessing Modal](../assets/images/screenshots/summary-reprocess.png)

Summary reprocessing generates a new summary from the existing transcription. This is faster than full reprocessing and preserves any edits you've made to the transcription text. Use it when you want to regenerate the summary with a different prompt or after making significant edits to the transcription. Access it from the same refresh menu by selecting "Reprocess summary", which opens the Regenerate summary dialog described in [Regenerating a summary](transcripts.md#regenerating-a-summary).

## Working with Multiple Recordings

The main view is designed to handle large libraries of recordings efficiently. You can combine multiple filters to find exactly what you're looking for. For example, you might filter for all "Meeting" tagged recordings from last week that mention "budget" in the transcription. The filters work together, narrowing down your results with each additional criterion.

When working with many recordings, consider using the sort options to organize by either creation date (when you uploaded or recorded) or meeting date (when the recording actually took place). This distinction is particularly useful when you're uploading older recordings or processing a backlog of audio files.

## Tips for Effective Use

To get the most out of the main view, develop a consistent tagging strategy early on. Create tags for different projects, clients, or meeting types, and apply them consistently. This small investment of time pays dividends when you need to find specific recordings later.

The search function is powerful but works best with specific terms. Instead of searching for common words like "the" or "meeting", search for unique terms, project names, or specific topics discussed in your recordings.

Make use of the notes section immediately after meetings while the context is fresh in your mind. These personal annotations become invaluable when revisiting recordings weeks or months later.

For long recordings, the chat interface can save significant time. Instead of reading through an entire hour-long transcription, ask the AI specific questions about decisions made, action items assigned, or topics discussed.

Remember that the interface updates in real-time. When you upload a new recording or when transcription completes, the interface will automatically refresh to show the latest status. You don't need to manually reload the page to see updates.

## Collaboration Features (Optional)

If you're working with a team or family, Speakr's collaboration features help you automatically share recordings with the right people. This section covers groups, group tags, and sharing - all optional but powerful when you need them.

### Understanding Groups and Group Tags

**Groups** are collections of users who regularly work together (e.g., "Engineering Team", "Family", "Sales Department"). Your administrator creates and manages groups, and you're automatically a member of any groups you've been added to.

**Group Tags** are special tags that belong to a group. When you apply a group tag to a recording, all current members of that group automatically get access to it. This is perfect for project-specific content, department meetings, or family events that everyone should see.

### Using Group Tags to Share Recordings

If your administrator has created groups and group tags for you:

1. When creating or editing a recording, click the **tag icon** in the metadata bar
2. Look for tags that show a group indicator (these are your group tags)
3. Select any group tag to apply it
4. All group members instantly receive access to this recording

Group tags can also include custom AI prompts for specialized summaries and retention policies for automatic cleanup. For example, a "Daily Standup" group tag might auto-delete recordings after 14 days, while a "Legal Consultations" tag keeps recordings permanently.

### Individual Sharing

For one-off collaborations or sharing with specific people outside your groups:

1. Open the recording you want to share
2. Click the **share icon** (users icon) in the toolbar
3. Search for the user's name and select them
4. Choose their permission level:
    - **View Only**: Can read and listen, but not edit
    - **Edit**: Can modify metadata, notes, and summary
    - **Reshare**: Can share with additional users
5. Click to add them - they immediately receive access

### Personal Notes on Shared Recordings

When someone shares a recording with you, you can add your own private notes that only you can see. This is perfect for tracking your action items or personal observations without cluttering the shared content. Your notes are completely separate from the recording owner's notes and the shared summary.

To add personal notes to a shared recording, simply click on the **Notes** tab and start typing. These notes are yours alone and won't be visible to the recording owner or other people who have access.

### Viewing Recordings Shared With You

Recordings that others have shared with you appear in your main recording list with a subtle visual indicator. Use the **From others** filter in the sidebar to view only recordings others have shared with you, making it easy to focus on collaborative content.

For complete details on all collaboration features, see the [Sharing & Collaboration guide](sharing.md).

## Creating New Content

Now that you understand how to navigate and interact with existing recordings in the main view, let's explore how to create new content. Speakr offers two ways to add recordings to your library: uploading existing audio files or recording directly in your browser.

---

Next: [Recording and Uploading Audio](recording.md) →