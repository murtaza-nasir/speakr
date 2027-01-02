# System Settings

System Settings is where you configure the fundamental behaviors that affect every user and recording in your Speakr instance. These global parameters shape how the system operates, from technical limits to user-facing features.

![System Settings](../assets/images/screenshots/admin-system-settings.png)

## Transcript Length Limit

The transcript length limit determines how much text gets sent to the AI when generating summaries or responding to chats. This seemingly simple number has a big effect on both quality and cost.

When set to "No Limit," the entire transcript goes to the AI regardless of length. This ensures the AI has complete context but can become expensive for long recordings. A two-hour meeting might generate 20,000 words of transcript, consuming significant API tokens and potentially overwhelming the AI model's context window. This limit will also be applied to the speaker auto-detection feature in the speaker identification modal.

Setting a character limit (like 50,000 characters) creates a ceiling on API consumption. The system will truncate very long transcripts, sending only the beginning portion to the AI. This keeps costs predictable but might mean the AI misses important content from later in the recording.

The sweet spot depends on your use case. For typical meetings under an hour, 50,000 characters usually captures everything. For longer sessions, you might increase this limit or train users to split recordings. Monitor your API costs and user feedback to find the right balance.

## Default Storage Quota

**`default_storage_quota_mb`** (default 0, no limit) is the storage quota given to accounts created after it is set, by an administrator, by registration or by SSO. The quota of an existing account does not change; it is set per user in Edit User. See [Storage Quotas](user-management.md#storage-quotas).

## Maximum File Size

Two separate caps apply depending on file type:

- **`max_file_size_mb`** (default 250 MB) — applies to audio uploads. Protects storage from runaway audio.
- **`max_audio_only_video_size_mb`** (default 4 × `max_file_size_mb`, ≈ 1000 MB) — applies to **any** video file regardless of whether the video stream will be kept. Video files are typically much larger than the audio they contain, so they get their own (larger) ceiling.

When chunking is enabled (`ENABLE_CHUNKING=true`, the default), the upload route lets files through above these caps and chunks them on the server for the ASR call. An upload larger than the higher of the two caps is refused in either case. When chunking is off, the caps are enforced strictly. Files whose **extracted audio** still exceeds `max_file_size_mb` are rejected with a clear error when chunking is off; with chunking on, the chunking pipeline handles them.

The "Keep audio only" toggle on the upload form determines whether the video stream is retained — it no longer affects the size cap (that's controlled by file type). Use it when you specifically don't want the video kept on disk.

Raising these limits allows longer recordings but requires careful consideration. Larger files take longer to upload, consume more storage, and might timeout during processing. Your server needs enough memory to handle these files, and your storage must accommodate them. Network timeouts, browser limitations, and user patience all factor into what's practical.

If users frequently hit the limit, consider whether they really need single recordings that long. Often, splitting long sessions into logical segments produces better results - easier to review, faster to process, and more focused summaries.

## Version history

With the `enable_version_history` setting (`ENABLE_VERSION_HISTORY` in `.env`, default `false`), a transcript, a summary or notes are kept as an earlier version when the text is changed or replaced. The owner of a recording can compare the versions and restore them (see [Version history](../user-guide/transcripts.md#version-history)). Each user can turn the history off for their own recordings under **Account → Preferences**.

These settings take effect without a restart. The environment variable sets the default until an override is saved in System Settings.

| Setting | Environment variable | Default | Effect |
|---|---|---|---|
| `enable_version_history` | `ENABLE_VERSION_HISTORY` | `false` | Earlier versions are kept from the time this setting is turned on. When it is turned off, no new versions are kept, and the stored ones are hidden and removed at their age limit. With an age limit of `0`, the stored versions are not removed. |
| `version_history_days` | `VERSION_HISTORY_DAYS` | `90` | Days after which a version is removed. With `0`, versions are kept without a time limit. |
| `version_history_max_versions` | `VERSION_HISTORY_MAX_VERSIONS` | `20` | Versions kept of each transcript, summary and notes. The oldest are removed first. |
| `version_history_max_kb` | `VERSION_HISTORY_MAX_KB` | `1024` | Space for the versions of one recording, in KB. The oldest versions of the text with the most stored data are removed first. |

When people with edit access change a recording many times, their changes are combined into one version as soon as the limits are reached, so that the versions of the owner are kept.

The versions are stored in the database. The newest version of a text is a compressed copy, about a quarter of the size of a transcript, and each older version is stored as the differences from the next one. The size of a version with a few corrected words is less than 1 KB. The versions are included in database backups.

## Saved Ambrose chats

With the `enable_persistent_chats` setting (`ENABLE_PERSISTENT_CHATS` in `.env`, default `false`), Ambrose chats are saved to the account of the user for the recording chat and on the Ask page. Saved chats can be opened after a reload, in another tab or on another device. Each user can keep or turn off chat history for their own account under **Account → Preferences** (see [Settings](../user-guide/settings.md#saved-chats)). When a user turns off chat history, the saved chats of that account are deleted. Saved chats are not shown to other users.

These settings take effect without a restart. The environment variable sets the default until an override is saved in System Settings.

| Setting | Environment variable | Default | Effect |
|---|---|---|---|
| `enable_persistent_chats` | `ENABLE_PERSISTENT_CHATS` | `false` | Saved chats are written and shown for users who keep chat history. When the setting is off, new chats are not saved: the chats of a recording are kept in the browser tab, and the conversation on the Ask page is not stored. Chats that were saved earlier are hidden but not deleted, and are still removed at the end of the retention period. The hidden chats are shown again when the setting is turned on. |
| `chat_history_days` | `CHAT_HISTORY_DAYS` | `90` | Days after which a saved Ambrose chat is removed, based on the last question in the chat. With `0`, chats are kept without a time limit. Pinned chats are removed as well. A changed value applies at the next hourly cleanup. |
| `chat_lost_access` | `CHAT_LOST_ACCESS` | `keep` | What happens to saved answers when a user loses access to a recording of another person. See [Lost access to a recording](#lost-access-to-a-recording). |
| `max_chats_per_recording` | `MAX_CHATS_PER_RECORDING` | `20` | Saved Ambrose chats kept for one recording and user. Counts non-empty chats. With `0`, there is no limit. |
| `max_ask_chats_per_user` | `MAX_ASK_CHATS_PER_USER` | `50` | Saved Ask Ambrose chats kept per user. Counts non-empty chats. With `0`, there is no limit. |

At the hourly cleanup, chats without messages are removed after 24 hours, and chats past the age limit are removed also when saved chats are turned off. When a user reaches one of the two chat limits, a new chat is refused with `chat_limit_reached` until the user deletes a chat. Imported tab chats count toward the same limits, up to 20 chats per import.

When saved chats are turned off, the stored chats are hidden. A user who still has saved chats can delete all of them under **Account → Preferences**.

### Lost access to a recording

Ambrose can answer from every recording that a user can open, including recordings shared by other people. The ids of the recordings that were given to the model are stored with each saved answer: recordings found by a search, read by a tool, or linked in the answer. When a share ends or the owner deletes the recording, the saved chats of the people who had access are handled according to the `chat_lost_access` setting:

| Value | Effect |
|---|---|
| `keep` | The chats are kept. A link to the recording is shown as unavailable. |
| `answers` | Each answer that used the recording is deleted together with its question. Later answers are kept, also when they repeat something from the recording. |
| `following` | The first such question and everything after it are deleted. |
| `chat` | The whole chat is deleted. |

- With every value except `keep`, the stored summary of a long conversation is deleted as well.
- A stricter value also applies to access that was lost earlier. The affected chats are changed at the next hourly cleanup, and the deletion cannot be undone.
- Answers about a user's own recordings are kept, also after the user deletes the recording.
- A chat about the recording itself is always deleted when the share ends or the recording is deleted.
- When internal sharing is turned off for the whole server, chats are not deleted, because the shares are kept. Chats about a shared recording are hidden until internal sharing is turned on again.

## Recording attachments

Owners can attach files, such as slides or an agenda, to their recordings. The files are listed in the Notes tab of a recording (see [Files](../user-guide/transcripts.md#files)). Attachments are off on a new installation. To turn them on, open **Admin → System Settings**, edit `enable_attachments` and save it as on, or set `ENABLE_ATTACHMENTS=true` in `.env`.

These settings take effect without a restart. The environment variable sets the default until an override is saved in System Settings.

| Setting | Environment variable | Default | Effect |
|---|---|---|---|
| `enable_attachments` | `ENABLE_ATTACHMENTS` | `false` | Owners can attach files to recordings, and everyone with access to a recording inside Speakr can download them. While this setting is off, the recording page has no file controls, existing files are kept and hidden, and uploads and downloads are blocked. An owner can still delete a stored file through the API. |
| `max_attachment_size_mb` | `MAX_ATTACHMENT_SIZE_MB` | `10` | Positive whole MB per file (1 MB = 1,048,576 bytes). A lower limit applies to new uploads only. Allow room for multipart form data in the request limit of the reverse proxy. |
| `max_attachments_per_recording` | `MAX_ATTACHMENTS_PER_RECORDING` | `20` | Positive whole number of files on one recording. An upload past the limit is refused with `409` and the code `too_many_attachments`. Files already attached are kept when the limit is lowered. |
| `allowed_attachment_extensions` | `ALLOWED_ATTACHMENT_EXTENSIONS` | empty | Extensions a new file may have, such as `doc, docx, txt`. Commas, spaces, semicolons and new lines separate the entries, and empty pieces such as a trailing comma are ignored: `pdf docx`, `pdf; docx` and `.pdf, .docx,` are all saved as `pdf,docx`. Each entry is 1 to 16 letters or digits, with or without a leading dot, in any case. Empty allows every extension, including a file with no extension. A value of separators only is empty. A file is judged by the final extension of its cleaned name, ignoring case: `notes.PDF` matches `pdf`, and `report.pdf.exe` matches `exe`. Only the name is checked, not the content of the file. An entry that is not an extension, such as `*.pdf`, `tar.gz` or `../pdf`, is never dropped. In System Settings the save is refused and the error names the invalid entries. In `.env` such a value is not empty: every new upload is refused until it is corrected, a warning in the log at startup names the invalid entries, and System Settings still shows that text. A list saved in System Settings applies in place of the `.env` value. Files already attached stay downloadable and deletable when the list changes. Merging recordings moves those files without checking the list again. |
| `allow_public_attachments` | `ALLOW_PUBLIC_ATTACHMENTS` | `true` | Owners may include files on individual [public links](../user-guide/sharing.md#creating-a-share-link). New links and links from before the upgrade exclude files by default. A link that includes files also includes files attached later. This setting has an effect only while `enable_attachments` is on. |

While `enable_attachments` or `allow_public_attachments` is off, file downloads on existing public links are blocked. The choice saved on each link applies again when the setting is turned back on. Stored files still count toward the [storage quota](user-management.md) of the owner while attachments are off.

When recordings are merged and the originals are deleted, the files of the originals are moved to the merged recording.

## ASR Timeout Settings

The ASR timeout determines how long Speakr will wait for advanced transcription services to complete their work. The default 1,800 seconds (30 minutes) handles most recordings, but you might need to adjust based on your transcription service and typical file sizes.

Setting this too low causes longer recordings to fail even when the transcription service is working normally. The recording appears stuck in processing, then eventually fails, frustrating users who must retry or give up. Setting it too high ties up system resources waiting for services that might have actually failed.

Your optimal timeout depends on your transcription service's performance and your users' recording lengths. Monitor processing times for successful transcriptions and set the timeout comfortably above your longest normal processing time. If you regularly process multi-hour recordings, you might need 3,600 seconds or more.

## Asynchronous WhisperX Jobs

The `asr_async_jobs` setting (`ASR_ASYNC_JOBS` in `.env`, default `true`) determines whether the asynchronous jobs API of the [WhisperX ASR service](whisperx-setup.md), version 0.5.0 and later, is used. With the setting on, the `capabilities` object of the service's `/health` answer is read before each transcription. When the jobs API is advertised, the audio is submitted as a job, the job is polled at the interval the service suggests, and the result is fetched and then deleted from the service. The synchronous `/asr` request is used for services without the jobs API, and for every service while the setting is off.

With the jobs API in use:

- The remote job id is saved on the processing job. A retry after a failed attempt or a restart of Speakr polls the same job. The audio is submitted again only when the service no longer knows the job or its result has expired.
- Each submit has an `Idempotency-Key` header built from the recording, the processing job, the audio and the transcription parameters, so a repeated submit is attached to the job already running.
- After a busy answer (503, or 413 with `Retry-After`), the submit is repeated once the `Retry-After` time has passed, within the ASR timeout.
- A transcription that has no processing job to save the job id on cannot be resumed: a chunk of a chunked transcription, incognito mode and the voice check. Its job is deleted from the service when the attempt fails, and its `Idempotency-Key` is built from the recording or the user, the chunk number and the audio.

To find out which path a transcription took, see [WhisperX Asynchronous Jobs](../troubleshooting.md#whisperx-asynchronous-jobs). The technical details are in [Job Queue System](../advanced/job-queue-system.md#5-asynchronous-jobs-of-the-whisperx-asr-service).
- After a job error marked as not retryable, such as `audio_too_long` or `file_too_large`, the recording is marked failed without a retry. Other job errors are retried up to `JOB_MAX_RETRIES`.
- The ASR timeout applies to each attempt. A job still running at the timeout is kept on the service, and the next attempt resumes it.
- When a recording or its processing job is deleted, the remote job is cancelled on the service.
- A remote job that has ended for good is deleted from the service: a job reported as failed, cancelled or interrupted, and a job still saved when the processing job fails without a retry left. A job kept for the next attempt is not deleted. If the service cannot be reached, the job id stays saved and the deletion is tried again when the processing job is retried, deleted or cleaned up.
- The stage reported by the service is part of the job queue status. A progress fraction is stored on the processing job, as `progress_done` out of a `progress_total` of 100, only when the service does not mark it as estimated (`fraction_estimated`). An estimated fraction is written to the log and is not shown. See [Progress and Stage](../advanced/job-queue-system.md#6-progress-and-stage).
- When a running transcription is canceled in the processing queue, the remote job is deleted from the service.

## Live Text

With the `enable_live_text` setting (`ENABLE_LIVE_TEXT` in `.env`, default `false`), a draft of the spoken text is shown while a recording is made in the browser. The live text panel is described in the user guide under [Live Text](../user-guide/recording.md#live-text).

- **Transcription service.** The recording is cut at pauses into pieces of about 8 to 16 seconds. Each piece is transcribed with the settings of the recording: the language, hotwords, initial prompt and transcription model that apply when the recording starts. Any configured service can be used. A piece without a result after 60 seconds is skipped. With a service that is polled for its result, such as AssemblyAI, FunASR or Tencent, the delay is longer. By default, the full recording is transcribed again after the upload, so the use of the service is about doubled. Both transcriptions count toward the monthly transcription budget of the user. With a paid service, both are charged.
- **Live text as the transcript.** See [Live text as the transcript](#live-text-as-the-transcript).
- **Speakers.** Speakers are distinguished when the service returns voice embeddings (`ASR_RETURN_SPEAKER_EMBEDDINGS=true` with the WhisperX ASR service). The voice embeddings of a running recording are stored and deleted together with the text. With other services, the lines have no speaker labels.
- **Chat.** Questions about a running recording are answered by the chat model and count toward the monthly token budget of the user.
- **Load.** Pieces are transcribed outside the processing queue, at most one at a time for each user and two at a time in each worker process. The delay is longer while a long recording is transcribed on the same GPU. A notice with the delay is then shown to the user.
- **Storage.** The sound of a piece is not stored for live text. The text is stored in the database until the recording is uploaded or discarded, and for at most a day after the last piece.
- **Exceptions.** Live text is not available in incognito mode, for a recording that is continued after a reload, on the offline recorder page and for meeting bots. The setting is without effect while `DISABLE_BROWSER_RECORDING` is on.

### Live text as the transcript

With the `live_text_as_transcript` setting (`LIVE_TEXT_AS_TRANSCRIPT` in `.env`, default `false`), the transcript of a recording is made from the live text, without a second transcription of the recording. The title, the summary and all other steps are the same as for any recording.

- **Missing parts.** After the upload, the stored audio is compared with the live text. Parts with sound but without live text are transcribed, for example after a lost connection or while the panel was hidden. Only these parts are charged and counted in addition to the live text.
- **Speaker labels.** The speaker labels of the live text are not used for the transcript. The speakers of the whole recording are labeled in a separate step after the upload. For this step, version 0.7.1 or later of the WhisperX ASR service is required (`speakers_only` in the capabilities of `/health`). When speaker labels are on and the service does not have this capability, the recording is transcribed in full. For a service without speaker labels, no separate step is required.
- **Full transcription.** The recording is also transcribed in full when more than half of the live text is missing, when another language, model, prompt or list of hotwords was chosen after the start of the recording, when the lengths of the audio and the live text differ, when the recording is trimmed or joined with others, and after any error. The reason is written to the log.
- **Accuracy.** Each piece is transcribed without the text before it. In a test with 20 public meeting recordings in English (3 to 9 people) and the WhisperX ASR service, 30.3% of the words had an error with the live text and 29.1% with a full transcription. The error rates are high because people often speak at the same time in these recordings. For the most accurate transcript, leave the setting off. A single recording can be transcribed in full at any time with **Reprocess**.

## Automatic Transcript Corrections

Each user can keep a list of replacement rules under **Account > Prompt options > Automatic transcript corrections**. The rules of the recording owner are applied to a transcript after transcription and before the transcript is saved. The [user guide](../user-guide/settings.md#automatic-transcript-corrections) describes the rules.

The `transcript_corrections` setting is on by default. Its variable in `.env` is `TRANSCRIPT_CORRECTIONS`. With the setting off:

- The section is not shown on the account page.
- The saved rules of every account are kept and are not applied.
- A rule list sent with the account form is ignored.

Turning the setting off does not change a transcript that was corrected earlier.

## Login Lock

Wrong passwords on the sign-in page are counted for each account and client address. After `login_max_failed_attempts` wrong passwords (default `5`) from one address for one account, password sign-in for that account from that address is refused for `login_lockout_minutes` (default `15`), even with the correct password. Sign-ins from other addresses are not affected: the owner can still sign in from elsewhere, and an account cannot be locked for everyone by repeated guesses from one address. To turn the lock off, set `login_max_failed_attempts` to `0`.

For a locked account, the same message is shown as for a wrong password. The count is reset by a correct password before the limit is reached. In User Management, a locked account has a lock icon beside its username, and every lock on the account is ended with **Unlock login** in the Edit User dialog. The lock also ends when a new password is set by an administrator or through a password-reset email. SSO sign-in is not affected.

Behind a reverse proxy, the client address is read from the proxy's `X-Forwarded-For` header, as for the per-address limit below. Set `TRUSTED_PROXIES` as described in [Reverse-proxy hops](../getting-started/installation.md#reverse-proxy-hops) so that a client connecting to Speakr directly cannot choose its own address. Without a reverse proxy, set `TRUSTED_PROXY_HOPS=0`. IPv6 addresses are counted by their /64 network. Separately, 10 sign-in attempts per minute are allowed from one address.

## Default Timezone

Dates in generated titles (naming-template dates and default titles), in exported files and in the dates given to the AI are written in each user's timezone. A user's timezone is reported by their browser or chosen in Account → Preferences. The default timezone is used for users without one, for example accounts that only use the API or the watch folder. It is set in the [User defaults](#user-defaults) panel. On a new installation it is UTC; if the `TIMEZONE` variable from earlier versions is set, its value is used as the initial default. Stored dates and API responses are always UTC.

## Recording Disclaimer

The recording disclaimer appears before users start any recording session, making it perfect for legal notices, policy reminders, or usage guidelines. This markdown-formatted message ensures users understand their responsibilities before creating content.

Organizations often use this for compliance requirements - reminding users about consent requirements, data handling policies, or appropriate use guidelines. Educational institutions might note that recordings are for academic purposes only. Healthcare organizations could reference HIPAA compliance requirements.

!!! info "Full Markdown Support (v0.6.2+)"
    The recording disclaimer now supports **full markdown formatting**, including:

    - **Headings** - Structure your disclaimer with `# Main Title` and `## Sections`
    - **Lists** - Bulleted and numbered lists for clear requirements
    - **Bold and Italic** - Emphasize important terms with `**bold**` or `*italic*`
    - **Links** - Reference detailed policies with `[Privacy Policy](https://yoursite.com/privacy)`
    - **Code blocks** - Include examples or technical requirements
    - **Blockquotes** - Highlight key legal notices

    Example markdown disclaimer:
    ```markdown
    ## Recording Consent Required

    By starting this recording, you agree to:

    1. Obtain consent from all participants
    2. Comply with [company privacy policy](https://example.com/privacy)
    3. Handle recordings according to **GDPR** requirements

    > **Important**: Recordings containing sensitive information must be deleted within 30 days.
    ```

Keep disclaimers concise and relevant. Users see this message frequently, so lengthy legal text becomes an ignored click-through. Focus on the most important points, and link to detailed policies if needed. The markdown support lets you format the message clearly for better readability and comprehension.

## Upload Disclaimer

The upload disclaimer works just like the recording disclaimer, but it appears when users upload files rather than when they start recording. Every time a user drags and drops files or selects files for upload, they'll see this notice and must accept it before the files are queued for processing.

This is useful when uploaded files may contain third-party content or when your organization needs to remind users about data handling before they submit files to the system. The disclaimer supports full markdown formatting, just like the recording disclaimer.

!!! example "Example upload disclaimer"
    ```markdown
    ## Upload Policy

    By uploading files, you confirm that:

    - You have the right to share this content
    - No sensitive personal data is included without authorization
    - Files will be processed by external transcription services

    > See our [data handling policy](https://example.com/policy) for details.
    ```

Leave this field empty to disable the upload disclaimer entirely. When empty, file uploads proceed immediately without any prompt.

## Custom Banner

The custom banner displays a persistent message across the top of the main content area for all users. It's useful for announcements, maintenance notices, compliance reminders, or any message you want everyone to see when they use Speakr.

The banner appears below the header and above the main content. Users can dismiss it by clicking the X button, but it reappears on page refresh, ensuring the message stays visible as long as you have it configured.

Like the disclaimers, the banner supports full markdown formatting, so you can include bold text, links, and other formatting. Keep banner text short and to the point since it takes up screen space.

!!! example "Example banners"
    ```markdown
    **System update** — Speakr will be briefly unavailable on Sunday 10pm-12am for maintenance.
    ```

    ```markdown
    All recordings are subject to our [acceptable use policy](https://example.com/aup). Contact IT with questions.
    ```

Leave this field empty to hide the banner completely.

## User defaults

The **User defaults** panel lists the settings that every new account starts with. Each one has the control of the Account page. Users can change these settings afterwards.

| Default | Setting | Values | Built-in value |
|---|---|---|---|
| Interface theme | `default_ui_theme` | `default`, `classic`, `workspace`, `focus`, `desk`, `cards` | `cards` |
| Color scheme | `default_color_scheme` | `blue`, `emerald`, `purple`, `rose`, `amber`, `teal` | `emerald` |
| Player position | `default_audio_player_position` | `top`, `bottom` | `top` |
| Interface language | `default_ui_language` | a shipped language, such as `en` or `de` | `en` |
| Transcription language | `default_transcription_language` | `auto` or a language code | `auto` |
| Language for summaries, chat and translations | `default_output_language` | `auto` or an English language name, such as `German` | `auto` |
| Timezone | `default_timezone_mode` | `auto` (the zone of the user's browser), `fixed` (the default timezone) | `auto` |
| Default timezone | `default_timezone` | an IANA zone | `UTC` |
| Automatic summaries | `default_auto_summarization` | on, off | on |
| Automatic speaker labelling | `default_auto_speaker_labelling` | on, off | off |
| Event extraction | `default_extract_events` | on, off | off |

The defaults are written on an account when it is created: by registration, by an administrator, by a first SSO sign-in and by the admin account from `.env`.

**Existing accounts.** When you change a default and some accounts still have the previous default, their number is shown and you are asked whether to apply the change to them. With **Apply to N accounts**, only those accounts are updated. An account with any other value was changed by its user and stays as it is. The same holds for an account whose user changed the setting and later went back to the default value; such changes are recorded from this version on. With **New accounts only**, the default is saved and no account changes. With **Cancel**, the default stays as it was. Without such accounts, the default is saved without a question.

An account from before a setting existed has no stored value. It counts as having the previous default only when the missing value means that default: the standard theme, the blue color scheme, the player at the bottom, English, automatic language detection, the automatic timezone, summaries on, speaker labelling off and event extraction off.

**Timezone.** With `fixed`, new accounts get the default timezone as a fixed zone. With `auto`, the zone of each user's browser is saved as the user visits, and the default timezone is used only for accounts without a zone (see [Default Timezone](#default-timezone)).

**Automatic summaries** has no effect while `disable_auto_summarization` is on. **Automatic speaker labelling** needs a transcription service with voice profiles or contextual labelling.

Each change is recorded in the [audit log](audit-log.md) with the old and the new default and the number of accounts updated.

**API.** With `POST /admin/settings`, a default is saved as before and no existing account changes. With `"apply_to_existing": true` in the body, the accounts on the previous default are updated in the same request, and the response has `users_updated`. `GET /admin/user-defaults/<setting>/accounts` returns the number of accounts on the current default.

## Default look for new accounts

The **Interface theme** and **Color scheme** defaults (`default_ui_theme`, `default_color_scheme`) are set in the [User defaults](#user-defaults) panel. Without a saved value, new accounts start with the **Cards** theme and the **Forest Emerald** color scheme.

| Setting | Values | Default |
|---|---|---|
| `default_ui_theme` | `default`, `classic`, `workspace`, `focus`, `desk`, `cards` | `cards` |
| `default_color_scheme` | `blue`, `emerald`, `purple`, `rose`, `amber`, `teal` | `emerald` |

`default` is the standard theme, and `emerald` is the color scheme shown as Forest Emerald. A value outside the list is refused on this page. In `.env`, a value outside the list is replaced by `default` or `blue`, and a warning is written to the log.

Existing accounts keep their theme and color scheme unless you apply a changed default to them. Users who never picked a theme keep the standard theme with the blue color scheme, or the look they picked in a browser before themes were saved with the account. Users change both in Account settings.

On the sign-in, registration and password reset pages, and on recordings shared with a public link, the same defaults are shown in a browser with no theme or color scheme saved. In a browser where a theme or color scheme was picked before, that choice stays. After sign-in, the account's own theme and color scheme apply, and the defaults for new accounts are not used.

## Audio player position for new accounts

With the **Player position** default (`default_audio_player_position`) in the [User defaults](#user-defaults) panel, you choose where the audio player sits on a recording's page for every account created afterwards. The value is `top` (under the title) or `bottom` (under the transcript and summary). Without a saved value, new accounts get `top`.

A value outside the list is refused on this page. In `.env`, a value outside the list is replaced by `bottom`, and a warning is written to the log.

Existing accounts keep their position unless you apply a changed default to them. Users who never picked a position keep the player at the bottom. Users change it under **Account → Preferences → Player position**.

## Who Can Create Groups

The **permission_create_groups** setting decides who can create groups: `admins` (site admins only, the default), `selected` (site admins, users with **Can create groups** and members of groups with **Members can create groups**) or `everyone`. Any other value is refused on this page. A user who is not a site admin and creates a group becomes its group admin. See [Who Can Create Groups](group-management.md#who-can-create-groups).

## Who Users Can Find

The **user_search_scope** setting (`USER_SEARCH_SCOPE` in `.env`) decides who a user can find in the share window by typing part of a username:

| Value | Shown as | Part of a username finds |
|---|---|---|
| `everyone` | Everyone | Any account |
| `groups` | People in their groups | Only accounts that share a group with the user |
| `exact` | Exact username or email | Nobody |

At every level, the full username or the full email address finds its account, at least two characters are needed, and at most ten accounts are listed. An email address is matched only when it is typed in full, without regard to case, so no search tells whether part of an address exists. The results show usernames only; a site admin also gets the email address. Any other value is refused on this page.

The level also applies to the share request itself, so the search cannot be bypassed with a user id. A recording is shared with an account only when the person sharing could find that account in the search: at `everyone` any account, at `groups` an account in one of their groups, and at every level an account named by its full username or full email address. A request that names an account by its numeric id alone is refused at `exact`, and at `groups` for an account outside the person's groups, with the same answer as for an account that does not exist. Site admins are not restricted.

A script that calls `POST /api/recordings/<id>/share-internal` with `user_id` or `user_ids` needs `identifier` or `identifiers` as well at these two levels: the full username or the full email address of each person. Either field can also be sent without the ids.

Without a saved value and without `USER_SEARCH_SCOPE`, the level follows `show_usernames_in_ui`: `everyone` when usernames are shown, `exact` when they are hidden. A group admin who is not a site admin adds members by full username or full email address at every level. The user search of the admin pages is not affected.

## Privacy and Security Settings

The settings in this section were added for deployments with regulated data. The data concerned is described in [Privacy and regulated data](privacy.md). Each setting can also be set in `.env`, as listed under [Settings That Fall Back to .env](#settings-that-fall-back-to-env).

| Setting | Variable in `.env` | Default | Effect |
|---|---|---|---|
| `session_idle_timeout_minutes` | `SESSION_IDLE_TIMEOUT_MINUTES` | `0` | Minutes without a request after which the user of a browser session must sign in again. `0`: no idle timeout. |
| `sign_out_everywhere` | `SIGN_OUT_EVERYWHERE` | `default_on` | Whether signing out ends the sessions of the account in every browser. `default_off`: each user chooses, off until turned on. `default_on`: each user chooses, on until turned off. `always`: on for every account. See [Signing out of all browsers](#signing-out-of-all-browsers). |
| `api_query_tokens_enabled` | `API_QUERY_TOKENS_ENABLED` | `false` | `false`: an API token in the `?token=` query parameter is refused on every method. `true`: it is accepted on `GET` and `HEAD` requests. |
| `webhook_delivery_retention_days` | `WEBHOOK_DELIVERY_RETENTION_DAYS` | `30` | Days after which a webhook delivery record is removed. `0`: the records are kept without limit. |
| `webhook_omit_titles` | `WEBHOOK_OMIT_TITLES` | `false` | `true`: the recording title and the original file name are left out of webhook payloads. |
| `auto_export_delete_with_recording` | `AUTO_EXPORT_DELETE_WITH_RECORDING` | `false` | `true`: the automatically exported file is deleted together with its recording. |
| `incognito_temp_max_age_hours` | `INCOGNITO_TEMP_MAX_AGE_HOURS` | `6` | Hours after the last write at which a leftover temporary file of an incognito request is removed. |
| `disable_browser_recording` | `DISABLE_BROWSER_RECORDING` | `false` | `true`: recording in the browser is disabled. The "Record" tab of the new-recording dialog is hidden, and the microphone and screen capture are blocked in the browser with `Permissions-Policy: microphone=(), display-capture=()`. New recorder sessions are refused with 403 `browser_recording_disabled`, and no upload is exempt from the storage quota as an in-app recording. A recording left unfinished before the setting was turned on can still be saved or discarded. Uploads and meeting bots are unaffected. |
| `replay_duplicate_uploads` | `REPLAY_DUPLICATE_UPLOADS` | `false` | `true`: an upload of a file the same user already has is answered with the existing recording, and the file is not stored again. The user can still store a copy with "Upload as a new copy" in the processing queue, or with `allow_duplicate=true` through the API. An earlier recording that failed, is archived or has no audio is not reused, and neither is one made with other transcription options. `false`: the file is stored again as a new recording and marked "Duplicate file". Files from the watch folder and meeting bot recordings are always stored. See [Duplicate uploads](../user-guide/api-reference.md#upload-recording). |
| `audit_log_enabled` | `AUDIT_LOG_ENABLED` | `true` | `false`: no event is recorded in the audit log, except changes of the audit log settings and the reading, export and pruning of the log. |
| `audit_log_retention_days` | `AUDIT_LOG_RETENTION_DAYS` | `365` | Days after which a row of the audit log is removed. `0`: the rows are kept without limit. |
| `audit_log_store_ip` | `AUDIT_LOG_STORE_IP` | `full` | `full`, `truncated` (the `/24` network of an IPv4 address, the `/48` network of an IPv6 address) or `off`. |
| `audit_log_record_views` | `AUDIT_LOG_RECORD_VIEWS` | `true` | `false`: opening and playing a recording is not recorded. Downloads, exports, reads through API v1 and public link events are still recorded. |

### Audit log

Sign-ins, access to recordings, changes, shares and administrative actions are recorded in the audit log, which is on by default. The four `audit_log_*` settings above determine whether events are recorded, for how long the rows are kept, and whether the client address is stored. A change of one of these settings is itself recorded, also while the log is off. The events, the Audit log tab and the export are described in [Audit log](audit-log.md).

The setting `audit_log_notice_dismissed` holds whether the notice on the Audit log tab was dismissed. It has no other effect.

### Session idle timeout

With `session_idle_timeout_minutes` above `0`, the time of the last request is kept in the signed session cookie. A browser session without a request for longer than the value is ended at the next request: an API request is answered with `401`, and a page request is redirected to the sign-in page. The following rules apply:

- API tokens are not affected.
- The requests sent in the background of an open page (the notification count, the job queue status and the refresh of the CSRF token) are not counted as activity. A tab left open is therefore signed out as well.
- The "Remember me" cookie is not accepted while a timeout is set, and it is removed at the next request.
- No request is sent during a recording that is held in the browser (an incognito recording, or any recording with server-side chunks turned off). The value must be longer than the longest expected recording. Otherwise the upload at the end is answered with `401`, and an incognito recording, which is held in the memory of that tab only, is lost when the user signs in again in the same tab.

### Signing out of all browsers

By default, signing out ends the session of the current browser and the sessions of the account in every other browser, and the "Remember me" cookie of the current browser is removed. The setting `sign_out_everywhere` chooses the default of the switch in each account:

| Value | Shown in System settings as | Effect |
|---|---|---|
| `default_on` (default) | Users choose, on by default | The switch is on until the user turns it off. |
| `default_off` | Users choose, off by default | Each user can turn on **Sign out of all browsers when I sign out** in the account settings. |
| `always` | Always on for everyone | The switch is shown on and cannot be changed. A choice saved earlier is kept and applies again when the setting is changed back. |

The following rules apply:

- A user who has never changed the switch follows the setting, also after the setting is changed.
- Accounts that sign in with a password, through SSO or through LDAP are treated in the same way. The session at the SSO provider is not ended.
- When all sessions end, a copy of a session cookie or of a "Remember me" cookie is no longer accepted either.
- API tokens are not affected, and neither are the mobile app and other clients that use one. A sign-out request with an API token does not end any browser session.
- The end of a session through the idle timeout is not a sign-out and does not end the sessions in other browsers.
- A change of the switch is recorded in the [audit log](audit-log.md) as `auth.sign_out_everywhere.changed`.

!!! note "Recordings that are running in another browser"
    The session of the other browser ends without a question there. The recording continues in the open page, and its audio is kept in that browser until the user signs in there again with the same account.

    - **The page stayed open.** After **Stop** and **Upload**, the recording is uploaded once the user has signed in again in that browser and has opened Speakr. This also applies when recordings are sent to the server in parts while they run (`ENABLE_SERVER_RECORDING_CHUNKS=true`).
    - **The page was reloaded or closed during the recording.** The recording is offered for recovery after the sign-in. The audio since the last save is missing. A running recording is saved at the interval set by `RECORDING_CHUNK_SECONDS` (default `5`).
    - **Incognito recording.** The audio is held in the memory of the tab only and is lost when the page is reloaded or closed.

    Recordings that wait for their upload in another browser, such as those made on the offline recorder, are kept there. They are uploaded after the next sign-in with the same account, and deleted when another account signs in on that browser.

### Tokens in the query parameter

The `?token=` query parameter is deprecated, because a URL with a token is recorded in proxy logs and in the browser history. It is off by default, also on an installation upgraded from v0.11.4 or earlier, unless a value was saved for `api_query_tokens_enabled` on this page. A request that carries its token only in the query parameter is answered with `401` and the code `query_token_disabled`, on every method. Tokens in the `Authorization: Bearer`, `X-API-Token` and `API-Token` headers are accepted as before.

With `api_query_tokens_enabled` set to `true`, the parameter is accepted on `GET` and `HEAD` requests with a full-access token, and each response has the header `Deprecation: true`. The setting is meant for the time needed to change older clients.

Requests that cannot carry a header are affected as follows:

- The web interface is not affected. Its audio and video players are authenticated by the session cookie.
- Public links are not affected. The page and the audio of a public link are addressed by the id of the link.
- The ASR Voice Recorder integration is not affected. Its token is sent in the `secret` field of the upload form.
- A client that plays `GET /api/v1/recordings/{id}/audio?token=...` in a media element must be changed, or the setting must be turned on until it is changed. The audio is then requested with a header, for example with `fetch`, and played from the downloaded data, or a player with support for request headers is used.

### Voice identification through the API

`enable_voice_identify` (`ENABLE_VOICE_IDENTIFY`) is off by default. While it is on, an API client can send voice embeddings to `POST /api/v1/speakers/identify` and receives, for each embedding, the name of the saved speaker whose voice profile matches (see [Identify Voices](../user-guide/api-reference.md#identify-voices)). Voice profiles are biometric data, so three things are required together:

- this setting is on;
- the account has the permission **Can identify voices through the API** in its user edit dialog (see [User Management](user-management.md)), which is off for every account by default;
- the API token names the `voice` scope. A full-access token does not include it, no existing token gains it, and an SSO access token never has it.

Turning the setting or the permission off stops the tokens that already exist. Voice profiles are never returned by an endpoint, and the answer has no similarity score. Only the speakers of the account that owns the token are compared. Submitted embeddings are not stored or logged; each request is recorded in the [audit log](audit-log.md) as `voice.identified` with the id of the token and the number of embeddings. Each token may send 20 requests per minute (`API_TOKEN_RATE_LIMIT_VOICE`), each with at most 16 embeddings.

### Webhook delivery records

A delivery record holds the payload that was sent and the first 2,000 characters of the answer of the receiver. Every record older than `webhook_delivery_retention_days` is removed by the hourly cleanup, whatever its state. A delivery succeeds or fails for good within about an hour, so a record still waiting after the retention period belongs to a paused webhook. With `0`, no record is removed. See [Webhooks](webhooks.md#retention-of-delivery-records).

### Exported files of deleted recordings

With automatic export, the exported file of a deleted recording is renamed with the `[deleted]_` prefix by default, and its content is kept. This default was kept on purpose: the export folder is usually a notes vault in which the user edits the files, and notes that were exported in order to be kept would otherwise be removed by a retention rule. With `auto_export_delete_with_recording` set to `true`, the file is deleted together with the recording, whether the recording is deleted by a user, through the API or by a retention rule. Files renamed before the setting was turned on are not removed.

### Temporary files of incognito requests

Each incognito request has a folder of its own under `INCOGNITO_TEMP_DIR` (a variable in `.env` only; the default is `speakr-incognito` in the temporary folder of the system). The folder is removed before the request is answered. A folder left by a crash is removed at the next start and by the hourly cleanup, once nothing was written to it for `incognito_temp_max_age_hours`. Because of the age limit, the files of a request that is still running in another worker process are not removed. The value must therefore be longer than the longest incognito request.

## What's New After Updates

After an update, each user sees a short list of the release's new features once, the next time they open Speakr. The list is closed with **Got it** and is not shown again on any of the user's devices. Accounts created after the update do not see it for that release. Changes for administrators and for the API are described only in the [release notes](https://github.com/murtaza-nasir/speakr/releases).

A user who missed several updates sees the lists of all releases since their last visit, newest first, up to five releases.

The **show_whats_new** setting turns the dialog on or off for everyone. It is on by default; switch it off if you announce updates to your users yourself.

The list for each release is part of Speakr's translations, so it appears in the user's interface language, with English as the fallback.

## System-Wide Impact

Every setting on this page affects all users immediately. Changes take effect as soon as you save them, without requiring system restarts or user logouts. This immediate application means you should test changes carefully and communicate significant modifications to your users.

The refresh button reloads settings from the database, useful if multiple admins might be making changes or if you want to ensure you're seeing the latest values. The interface shows when each setting was last updated, helping you track changes over time.

## Troubleshooting Common Issues

When recordings fail consistently, check if they're hitting your configured limits. The error logs will indicate if files are too large or if processing is timing out. Users might not realize their recordings exceed limits, especially if they're uploading existing content rather than recording directly.

If API costs spike unexpectedly, review your transcript length limit. A single user uploading many long recordings could dramatically increase consumption if no limit is set. The combination of user activity and system settings determines your actual costs.

Processing backlogs might indicate your timeout is too high. If the system waits 30 minutes for each failed transcription attempt, a series of problematic files could block the queue for hours. Balance patience for slow processing with the need to fail fast when services are actually down.

## Settings That Fall Back to .env

The settings below can be set on this page or in `.env`. Until an admin saves a value on this page, the value from `.env` is used and the setting is marked **Set in .env**. Once a value is saved here, it takes effect without a restart, and later changes to the variable in `.env` are ignored. To return a setting to its `.env` value, open it and select **Use .env value**.

| Setting | Variable in `.env` |
|---|---|
| `allow_public_attachments` | `ALLOW_PUBLIC_ATTACHMENTS` |
| `allow_registration` | `ALLOW_REGISTRATION` |
| `allowed_attachment_extensions` | `ALLOWED_ATTACHMENT_EXTENSIONS` |
| `api_query_tokens_enabled` | `API_QUERY_TOKENS_ENABLED` |
| `asr_async_jobs` | `ASR_ASYNC_JOBS` |
| `asr_timeout_seconds` | `ASR_TIMEOUT` |
| `audit_log_enabled` | `AUDIT_LOG_ENABLED` |
| `audit_log_record_views` | `AUDIT_LOG_RECORD_VIEWS` |
| `audit_log_retention_days` | `AUDIT_LOG_RETENTION_DAYS` |
| `audit_log_store_ip` | `AUDIT_LOG_STORE_IP` |
| `auto_export_delete_with_recording` | `AUTO_EXPORT_DELETE_WITH_RECORDING` |
| `default_audio_player_position` | `DEFAULT_AUDIO_PLAYER_POSITION` |
| `default_auto_speaker_labelling` | `DEFAULT_AUTO_SPEAKER_LABELLING` |
| `default_auto_summarization` | `DEFAULT_AUTO_SUMMARIZATION` |
| `default_color_scheme` | `DEFAULT_COLOR_SCHEME` |
| `default_extract_events` | `DEFAULT_EXTRACT_EVENTS` |
| `default_output_language` | `DEFAULT_OUTPUT_LANGUAGE` |
| `default_timezone_mode` | `DEFAULT_TIMEZONE_MODE` |
| `default_transcription_language` | `DEFAULT_TRANSCRIPTION_LANGUAGE` |
| `default_ui_language` | `DEFAULT_UI_LANGUAGE` |
| `default_ui_theme` | `DEFAULT_UI_THEME` |
| `deletion_mode` | `DELETION_MODE` |
| `disable_browser_recording` | `DISABLE_BROWSER_RECORDING` |
| `enable_attachments` | `ENABLE_ATTACHMENTS` |
| `enable_auto_deletion` | `ENABLE_AUTO_DELETION` |
| `enable_email_verification` | `ENABLE_EMAIL_VERIFICATION` |
| `enable_incognito_mode` | `ENABLE_INCOGNITO_MODE` |
| `enable_internal_sharing` | `ENABLE_INTERNAL_SHARING` |
| `enable_live_text` | `ENABLE_LIVE_TEXT` |
| `enable_version_history` | `ENABLE_VERSION_HISTORY` |
| `version_history_days` | `VERSION_HISTORY_DAYS` |
| `version_history_max_versions` | `VERSION_HISTORY_MAX_VERSIONS` |
| `version_history_max_kb` | `VERSION_HISTORY_MAX_KB` |
| `live_text_as_transcript` | `LIVE_TEXT_AS_TRANSCRIPT` |
| `enable_public_sharing` | `ENABLE_PUBLIC_SHARING` |
| `enable_stream_options` | `ENABLE_STREAM_OPTIONS` |
| `enable_voice_identify` | `ENABLE_VOICE_IDENTIFY` |
| `firefox_direct_pages` | `FIREFOX_DIRECT_PAGES` |
| `fold_system_messages` | `FOLD_SYSTEM_MESSAGES` |
| `global_retention_days` | `GLOBAL_RETENTION_DAYS` |
| `help_center_label` | `HELP_CENTER_LABEL` |
| `help_center_url` | `HELP_CENTER_URL` |
| `incognito_mode_default` | `INCOGNITO_MODE_DEFAULT` |
| `incognito_temp_max_age_hours` | `INCOGNITO_TEMP_MAX_AGE_HOURS` |
| `job_failed_retention_hours` | `JOB_FAILED_RETENTION_HOURS` |
| `llm_connect_timeout` | `LLM_CONNECT_TIMEOUT` |
| `llm_max_retries` | `LLM_MAX_RETRIES` |
| `llm_request_timeout` | `LLM_REQUEST_TIMEOUT` |
| `llm_write_timeout` | `LLM_WRITE_TIMEOUT` |
| `local_speaker_embeddings` | `LOCAL_SPEAKER_EMBEDDINGS` |
| `match_speakers_across_chunks` | `MATCH_SPEAKERS_ACROSS_CHUNKS` |
| `max_attachment_size_mb` | `MAX_ATTACHMENT_SIZE_MB` |
| `max_attachments_per_recording` | `MAX_ATTACHMENTS_PER_RECORDING` |
| `max_concurrent_uploads` | `MAX_CONCURRENT_UPLOADS` |
| `meeting_bot_default_name` | `MEETING_BOT_DEFAULT_NAME` |
| `meeting_bot_image` | `MEETING_BOT_IMAGE` |
| `meeting_bot_max_concurrent` | `MEETING_BOT_MAX_CONCURRENT` |
| `meeting_bot_max_minutes` | `MEETING_BOT_MAX_MINUTES` |
| `meeting_bot_max_per_user` | `MEETING_BOT_MAX_PER_USER` |
| `meeting_bot_shared_recording` | `MEETING_BOT_SHARED_RECORDING` |
| `prefix_cache_optimized_prompts` | `PREFIX_CACHE_OPTIMIZED_PROMPTS` |
| `recording_tombstone_days` | `RECORDING_TOMBSTONE_DAYS` |
| `registration_allowed_domains` | `REGISTRATION_ALLOWED_DOMAINS` |
| `registration_requires_approval` | `REGISTRATION_REQUIRES_APPROVAL` |
| `replay_duplicate_uploads` | `REPLAY_DUPLICATE_UPLOADS` |
| `require_email_verification` | `REQUIRE_EMAIL_VERIFICATION` |
| `session_idle_timeout_minutes` | `SESSION_IDLE_TIMEOUT_MINUTES` |
| `show_usernames_in_ui` | `SHOW_USERNAMES_IN_UI` |
| `sign_out_everywhere` | `SIGN_OUT_EVERYWHERE` |
| `sso_api_allowed_clients` | `SSO_API_ALLOWED_CLIENTS` |
| `sso_api_client_names` | `SSO_API_CLIENT_NAMES` |
| `sso_api_client_scopes` | `SSO_API_CLIENT_SCOPES` |
| `sso_api_exchange_clients` | `SSO_API_EXCHANGE_CLIENTS` |
| `sso_api_exchange_provisioning` | `SSO_API_EXCHANGE_PROVISIONING` |
| `sso_api_scopes` | `SSO_API_SCOPES` |
| `sso_api_subject_claim` | `SSO_API_SUBJECT_CLAIM` |
| `sso_api_tokens_enabled` | `SSO_API_TOKENS_ENABLED` |
| `text_model_cache_breakpoints` | `TEXT_MODEL_CACHE_BREAKPOINTS` |
| `transcript_corrections` | `TRANSCRIPT_CORRECTIONS` |
| `user_search_scope` | `USER_SEARCH_SCOPE` |
| `users_can_delete` | `USERS_CAN_DELETE` |
| `video_passthrough_asr` | `VIDEO_PASSTHROUGH_ASR` |
| `video_retention` | `VIDEO_RETENTION` |
| `webhook_delivery_retention_days` | `WEBHOOK_DELIVERY_RETENTION_DAYS` |
| `webhook_omit_titles` | `WEBHOOK_OMIT_TITLES` |

A switch reads `true`, `1` or `yes` in any case as on, in `.env` and on this page alike. Any other value is off, an empty one included: `ALLOW_REGISTRATION=` keeps registration closed. A variable that is not in `.env` at all gives the built-in default.

## Environment Variable Configuration

Beyond the UI-configurable settings above, several environment variables in your `.env` file control fundamental system behaviors. Variables that are not in the table above require a restart to take effect.

### Interface Customization

**HELP_CENTER_URL**: Adds a Help Center link to the user menu (on both the main app and the account/admin pages), opening in a new tab. Point it at your own FAQ, tutorial, or intranet page so users find your organization's guidance instead of the technical documentation. Unset by default (no link shown).

**HELP_CENTER_LABEL**: Optional custom label for the Help center link. When unset, a localized "Help center" label is used.

**DEFAULT_UI_THEME**: Interface theme for new accounts and for signed-out pages in a browser with no saved theme. One of `default`, `classic`, `workspace`, `focus`, `desk` or `cards`. Default: `cards`. See [Default look for new accounts](#default-look-for-new-accounts).

**DEFAULT_COLOR_SCHEME**: Color scheme for new accounts and for signed-out pages in a browser with no saved color scheme. One of `blue`, `emerald` (Forest Emerald), `purple`, `rose`, `amber` or `teal`. Default: `emerald`.

**DEFAULT_AUDIO_PLAYER_POSITION**: Audio player position on a recording's page for new accounts. One of `top` or `bottom`. Default: `top`. See [Audio player position for new accounts](#audio-player-position-for-new-accounts).

**DEFAULT_UI_LANGUAGE**, **DEFAULT_TRANSCRIPTION_LANGUAGE**, **DEFAULT_OUTPUT_LANGUAGE**, **DEFAULT_TIMEZONE_MODE**, **DEFAULT_AUTO_SUMMARIZATION**, **DEFAULT_AUTO_SPEAKER_LABELLING**, **DEFAULT_EXTRACT_EVENTS**: The other defaults for new accounts, with the values listed under [User defaults](#user-defaults). The switches take `true` or `false`. A value outside the list is replaced by the built-in value, and a warning is written to the log.

### Collaboration & Sharing

**ENABLE_INTERNAL_SHARING**: Controls user-to-user sharing capabilities. Set to `true` to enable internal sharing features, allowing users to share recordings with specific colleagues. Required for group functionality. Default: `false`.

**SHOW_USERNAMES_IN_UI**: Controls whether the owner's username is displayed on recordings shared with a user. While the value is `false`, a recipient also cannot see the usernames of the other recipients. The owner of a recording always sees the usernames of its recipients, and a person who shares a recording onward always sees the usernames of the people they added. Default: `false`. While `USER_SEARCH_SCOPE` is not set, it also sets who users can find when sharing: `everyone` when `true`, `exact` when `false`.

**USER_SEARCH_SCOPE**: Who a user can find in the share window by typing part of a username. One of `everyone`, `groups` (only people in one of the user's groups) or `exact` (the full username or the full email address is needed). Default: follows `SHOW_USERNAMES_IN_UI`. See [Who Users Can Find](#who-users-can-find).

**ENABLE_PUBLIC_SHARING**: The switch for public share links. With `true`, public links are created by users who have the permission, and existing links are served. With `false`, no link is created, and every existing link is answered with `404` until the value is `true` again; the links are not deleted. The link of a user whose permission to share publicly was withdrawn is answered with `404` in the same way. Default: `true`.

### User Permissions

**USERS_CAN_DELETE**: Determines whether regular users can delete their own recordings. When `true`, users see delete buttons for their recordings. When `false`, only administrators can delete recordings. This helps prevent accidental data loss and maintains content retention for compliance. Default: `true`.

### Retention & Auto-Deletion

**ENABLE_AUTO_DELETION**: Enables the automated retention system. When `true`, recordings older than the retention period are automatically processed for deletion. Default: `false`.

**GLOBAL_RETENTION_DAYS**: Global retention period in days for recordings without tag-specific retention. Set to `0` to disable auto-deletion. Tag-level retention policies can override this default. Default: `0` (disabled).

**DELETION_MODE**: Controls what gets deleted. The default, `full_recording`, removes everything. `audio_only` removes audio files but preserves transcriptions and metadata, so a searchable record remains while storage space is saved.

For detailed retention configuration, see the [Retention & Auto-Deletion](retention.md) guide.

### Background Processing Queues

Speakr uses separate job queues for transcription and summarization to prevent slow ASR processing from blocking quick summary generation.

**JOB_QUEUE_WORKERS**: Number of workers for transcription jobs (ASR processing). These are slow jobs that can take 5-30 minutes. Default: `2`.

**SUMMARY_QUEUE_WORKERS**: Number of workers for summary jobs (LLM API calls). These are fast jobs that typically complete in under a minute. Default: `2`.

**CONVERT_QUEUE_WORKERS**: Number of workers that convert uploads (codec conversion, compression, audio extraction from video) after the upload is answered. A converted file replaces the uploaded one, and its transcription is queued once the conversion is done. Each conversion keeps about one CPU core busy, and the convert queue takes turns between users like the others. A conversion takes seconds to a minute where a transcription takes minutes, so the default keeps well ahead of the transcription workers; raise it if many users upload large files at once. Set it to `0` to convert files during the upload request instead, as in earlier versions. Default: `2`.

**INDEX_QUEUE_WORKERS**: Number of workers that build the Inquire search chunks (embeddings) of completed recordings, when `ENABLE_INQUIRE_MODE` is on. The chunks are built after a recording is marked completed, and again after its transcript or speaker names are edited, in their own queue, so a slow embedding model does not delay the next transcription or summary. Default: `1`.

**JOB_MAX_RETRIES**: How many times a failed job will be retried before being marked as failed. Default: `3`.

**DB_POOL_SIZE**, **DB_MAX_OVERFLOW**, **DB_POOL_TIMEOUT**: The database connection pool of each gunicorn worker process. Each request thread and each job worker thread holds a connection while it works, and the process that owns the job queue runs both. `DB_POOL_SIZE` connections are kept open, up to `DB_MAX_OVERFLOW` more are opened when needed, and a thread that finds none free waits `DB_POOL_TIMEOUT` seconds before its request fails. The defaults are `10` kept open, an overflow that brings the total to the 8 request threads plus the job workers plus 6 (at least `10`; `11` with the default workers), and `30` seconds. Raise them when the log shows `QueuePool limit ... reached`. With PostgreSQL, the total over all processes (three in the image) must stay below the server's `max_connections`.

**DISABLE_TRANSCRIPT_UNICODE_REWRITE**: Set to `true` to skip the one-time rewrite that stores older transcripts without `\u` escapes, so non-Latin words are found by search. Default: `false`.

**TRANSCRIPT_UNICODE_REWRITE_DELAY_SECONDS**: Seconds after startup before that rewrite starts. Default: `30`.

In each queue, users take turns: every user with a waiting job gets one job started before anyone gets a second, whatever order the files were uploaded in.

**job_failed_retention_hours** (`JOB_FAILED_RETENTION_HOURS`): Hours a failed job is kept for the [Jobs](jobs.md) tab after it ended. Default: `168` (seven days). Completed jobs are kept for seven days. With `0`, failed jobs are kept until they are cleared. The cleanup is run once a day. The value can be changed on the settings page while Speakr runs.

The queues, their workers and every waiting, running or failed job can be watched on the [Jobs](jobs.md) tab of the admin page.

Jobs are persisted to the database and survive application restarts. If Speakr restarts while jobs are processing, they automatically resume from where they left off.

**These are threads, not processes.** `JOB_QUEUE_WORKERS` controls how many transcriptions run at once inside the one process that owns the queue, which is the right shape for this work: a worker spends its time waiting on an ASR endpoint or an LLM API rather than using CPU, so more threads means more concurrency without more memory.

They are a separate thing from gunicorn's `--workers`, which controls how many processes serve HTTP. The container runs three of those by default. Because Speakr's startup code runs in every process that imports the app, background work is claimed by exactly one of them: the others serve requests and enqueue jobs normally, but run no workers, no watch-folder monitor and no schedulers. Before v0.10.6-alpha every process ran its own copy, which could send the same recording to the ASR service once per gunicorn worker. Raising `--workers` for more request capacity is safe.

If the process that owns the background work is recycled or killed, the replacement claims it on startup and any job that was interrupted is recovered.

### Folders Feature

**`enable_folders`** (System Settings): Enable the folders organization feature. When `true` in System Settings, users can create folders to organize recordings with per-folder custom prompts and ASR settings. Default: `false`.

### Security & Session Cookies

**SESSION_COOKIE_SECURE**: When `true`, the session cookie is sent only over HTTPS. Set this to `true` for any production deployment behind TLS (Nginx Proxy Manager, Caddy, Traefik with a real certificate). Default: `true` when `APP_BASE_URL` is an https address, otherwise `false`, so that sign-in is possible on http://localhost and in a LAN without TLS. With `true`, sign-in over plain HTTP is not possible.

**REMEMBER_COOKIE_DAYS**: How long a sign-in with "Remember me" lasts, in days from the sign-in. The option is on the sign-in page for password and SSO sign-ins; without it, the sign-in ends when the browser is closed. The cookie follows `SESSION_COOKIE_SECURE` and is `SameSite=Lax`. Default: `30`.

When a password is changed, reset by email, or set by an administrator, the account is signed out of every browser. The browser in which the password was changed stays signed in. API tokens are also revoked when a password is reset by email or set by an administrator for another account; for a normal password change, select **Also revoke all API tokens**. Webhooks are not changed. Sign-ins made before v0.10.15 remain valid until the account's password is next set.

### Response compression

**RESPONSE_COMPRESSION**: When `true`, text responses (HTML, CSS, JavaScript, JSON, SVG) of 500 bytes or more are compressed with gzip by the app for browsers that accept gzip. Set it to `false` behind a reverse proxy that compresses with brotli or zstd, or that rewrites response bodies; see [Using a Reverse Proxy for SSL](../getting-started/installation.md#using-a-reverse-proxy-for-ssl). Read at startup. Default: `true`.

### Static file caching

**STATIC_IMMUTABLE_CACHE**: When `true`, a static file that is requested with the running release in its address (`?v=<version>`) is answered with `Cache-Control: public, max-age=2592000, immutable`, so it is not requested again for 30 days. The header is set only in a built release (the JavaScript bundle is present and in use, the version is known, and the app is not in debug mode); a source checkout keeps revalidating every file. The service worker file, `manifest.json` and the offline recorder page are always revalidated. Set it to `false` when static files are patched or mounted without a version change. Read at startup. Default: `true`.

### Firefox and private addresses

**FIREFOX_DIRECT_PAGES** (setting `firefox_direct_pages`): When `true`, Firefox loads the pages of Speakr itself while it is online, and the service worker does not answer them. Default: `false`.

Turn it on when all of the following apply: Speakr runs on a private address (a home or company network) behind HTTP/2, and its pages load incompletely in Firefox after a visit to a page on the public internet, for example the sign-in page of an SSO provider. The cause is the Local Network Access check of Firefox, which blocks these requests. The reverse proxy logs them with status 499.

With this setting, the [offline recorder](../user-guide/pwa.md#service-worker) is not shown in Firefox when the device is online and only the server cannot be reached, for example away from home with a mobile connection. Leave it off when your users record in Firefox in this situation. Other browsers are not affected.

A change applies in a browser after the next page load. The first page after the change can still be answered in the earlier way.

### Public Share Page Rendering

**READABLE_PUBLIC_LINKS**: When `true`, a public share page also carries the whole transcript as plain HTML (in a `<noscript>` block: a heading per speaker turn, a paragraph per segment), so that LLMs, scrapers and other readers that do not run JavaScript can read it. A browser shows the interactive transcript either way. When `false`, the transcript is in the page only as data for that view. Default: `false`.

### Admin User Creation

**SKIP_EMAIL_DOMAIN_CHECK**: When `true`, bypasses DNS validation of email domains when creating admin users via the setup script. Useful for development or when DNS lookups are restricted. Default: `false`.

### Speaker Profile Cleanup

**DELETE_ORPHANED_SPEAKERS**: Controls whether speaker profiles are automatically deleted when all their associated recordings are removed. When `false` (the default), speaker profiles and voice embeddings are preserved. When `true`, speakers with no remaining recordings are automatically cleaned up. Default: `false`.

### Video Retention

**VIDEO_RETENTION**: When enabled, uploaded video files keep their video stream for in-browser playback instead of extracting audio and discarding the video. The audio is extracted to a temporary file for transcription only, then cleaned up after processing. The video renders with a native `<video>` player alongside the transcript, with full seeking support via HTTP Range requests. All player controls (play/pause, seek, speed, volume) work identically. Ideal for presentations, lectures, and screen recordings. A retained video in fragmented MP4 format, as recorded by OBS, is remuxed into a regular MP4 without re-encoding at the start of its first transcription, so that seeking in the browser is fast; this applies to local storage only, and a file that does not parse as MP4 or fails the check after the remux is kept as uploaded. Default: `false`.

### Video Passthrough to ASR

**VIDEO_PASSTHROUGH_ASR**: When enabled, original video files are sent directly to the ASR backend without extracting audio first. This is useful for custom ASR backends that accept video files and handle audio extraction internally — for example, containers that extract multiple audio tracks from a video for separate processing. When active, video files bypass audio extraction, codec conversion, and chunking entirely. Audio file uploads are unaffected. This setting is independent of `VIDEO_RETENTION` — you can use either or both. Default: `false`.

!!! warning
    Only enable this if your ASR backend actually accepts video files. Standard services like OpenAI's Whisper API will reject video input.

### Concurrent Uploads

**MAX_CONCURRENT_UPLOADS**: Controls how many files can be uploaded simultaneously when batch uploading. Higher values speed up batch uploads but use more bandwidth and server resources. Default: `3`.

### Audio Compression

Speakr can automatically compress lossless audio uploads (WAV, AIFF) to save storage space. This happens transparently on upload - the original file is replaced with the compressed version.

**AUDIO_COMPRESS_UPLOADS**: Enable automatic compression of lossless uploads. When `true`, WAV and AIFF files are compressed on upload. Already-compressed formats (MP3, AAC, OGG, etc.) are never re-encoded. Default: `true`.

**AUDIO_CODEC**: Target compression format. Options:

- `mp3` - Lossy, excellent compatibility, smallest files (~90% reduction)
- `flac` - Lossless, preserves full quality (~50-70% reduction)
- `opus` - Modern lossy codec, efficient for speech

Default: `mp3`.

**AUDIO_BITRATE**: Bitrate for lossy codecs (MP3, Opus). Common values: `64k`, `128k`, `192k`. Ignored for FLAC. Default: `128k`.

### Secrets from files

Each secret in the table below can be given in two ways: as the value of its variable, or as the path of a file in a second variable with the suffix `_FILE`. The file form is intended for Docker and Kubernetes secrets, which are mounted into the container as files, so that no key is written in `.env` or in the compose file.

| Secret | File variable | Used for |
|--------|---------------|----------|
| `ADMIN_PASSWORD` | `ADMIN_PASSWORD_FILE` | Password of the first Site admin |
| `TEXT_MODEL_API_KEY` | `TEXT_MODEL_API_KEY_FILE` | Text model |
| `CHAT_MODEL_API_KEY` | `CHAT_MODEL_API_KEY_FILE` | Chat model |
| `TRANSLATION_MODEL_API_KEY` | `TRANSLATION_MODEL_API_KEY_FILE` | Translation model |
| `TRANSCRIPTION_API_KEY` | `TRANSCRIPTION_API_KEY_FILE` | Shared key of the transcription connectors |
| `ASR_API_KEY` | `ASR_API_KEY_FILE` | Transcription service at `ASR_BASE_URL` (WhisperX and other ASR endpoints, FunASR) |
| `TENCENT_SECRET_KEY` | `TENCENT_SECRET_KEY_FILE` | Tencent Cloud ASR |
| `EMBEDDING_API_KEY` | `EMBEDDING_API_KEY_FILE` | Embedding endpoint |
| `SMTP_PASSWORD` | `SMTP_PASSWORD_FILE` | Outgoing mail |
| `SSO_CLIENT_SECRET` | `SSO_CLIENT_SECRET_FILE` | OIDC client |
| `LDAP_BIND_PASSWORD` | `LDAP_BIND_PASSWORD_FILE` | Service account of the LDAP directory |
| `S3_ACCESS_KEY_ID` | `S3_ACCESS_KEY_ID_FILE` | S3-compatible storage |
| `S3_SECRET_ACCESS_KEY` | `S3_SECRET_ACCESS_KEY_FILE` | S3-compatible storage |
| `S3_SESSION_TOKEN` | `S3_SESSION_TOKEN_FILE` | S3-compatible storage |
| `MEETING_BOT_API_KEY` | `MEETING_BOT_API_KEY_FILE` | Meeting-bot service |
| `MEETING_BOT_WEBHOOK_SECRET` | `MEETING_BOT_WEBHOOK_SECRET_FILE` | Signature of the meeting-bot webhooks |
| `MS_CALENDAR_CLIENT_SECRET` | `MS_CALENDAR_CLIENT_SECRET_FILE` | Microsoft app registration of the meeting calendar |

The rules are the same for every row:

- A non-empty `NAME` takes precedence. `NAME_FILE` is used only when `NAME` is unset or empty.
- The file is expected in UTF-8. The secret is the first line that is neither blank nor a comment starting with `#`, without surrounding whitespace. A byte-order mark at the start of the file is ignored. A secret that begins with `#` or that needs leading or trailing spaces can only be given through `NAME`.
- A file that is missing, unreadable, not UTF-8 or without a value at startup is a configuration error. The variable is named in the log, and the start is refused. The path and the content of the file are never written to the log.
- A file that becomes unreadable while the app is running is reported once as a warning, and the secret is treated as unset until the file can be read again.
- Some secrets are read once at startup (the S3 credentials, the embedding key, the OIDC client secret, the transcription connector of the environment). The container is to be recreated after a secret file is replaced.
- A secret from a file is masked in the admin pages and in API output exactly like a secret from `.env`, and it is not copied into the database.

`SECRET_KEY_FILE` is not part of this table. It is the path where the generated session key is stored, and that file is created when it is missing.

A compose file with two secrets:

```yaml
services:
  app:
    image: learnedmachine/speakr:latest
    env_file:
      - .env
    environment:
      TEXT_MODEL_API_KEY_FILE: /run/secrets/text_model_api_key
      TRANSCRIPTION_API_KEY_FILE: /run/secrets/transcription_api_key
    secrets:
      - text_model_api_key
      - transcription_api_key
    volumes:
      - ./uploads:/data/uploads
      - ./instance:/data/instance

secrets:
  text_model_api_key:
    file: ./secrets/text_model_api_key.txt
  transcription_api_key:
    file: ./secrets/transcription_api_key.txt
```

With this file, `TEXT_MODEL_API_KEY` and `TRANSCRIPTION_API_KEY` are left out of `.env` or left empty. The secret files must be readable by the user of the container.

### Configuration Example

```bash
# Enable collaboration features
ENABLE_INTERNAL_SHARING=true
SHOW_USERNAMES_IN_UI=true
ENABLE_PUBLIC_SHARING=false

# User permissions
USERS_CAN_DELETE=false  # Only admins can delete

# Retention policy
ENABLE_AUTO_DELETION=true
GLOBAL_RETENTION_DAYS=90
DELETION_MODE=audio_only

# Audio compression (enabled by default)
AUDIO_COMPRESS_UPLOADS=true
AUDIO_CODEC=mp3
AUDIO_BITRATE=128k

# Speaker cleanup (preserve profiles by default)
DELETE_ORPHANED_SPEAKERS=false

# Video retention (keep video files for playback)
VIDEO_RETENTION=false

# Video passthrough (send raw video to ASR, for custom backends)
# VIDEO_PASSTHROUGH_ASR=false

# Concurrent uploads (default: 3)
MAX_CONCURRENT_UPLOADS=3

# Processing queue
JOB_QUEUE_WORKERS=2
JOB_MAX_RETRIES=3
```

After modifying environment variables, restart your Speakr instance for changes to take effect:
```bash
docker compose restart
```

---

Next: [Default Prompts](prompts.md) →