# User Management

The User Management tab is command central for controlling who has access to your Speakr instance and what they can do with it. Every user account flows through here, from initial creation to eventual removal, with all the monitoring and adjustments needed along the way. For system-wide usage patterns, check [system statistics](statistics.md).

![User Management](../assets/images/screenshots/admin-user-management.png)

## Understanding the User Table

When you open User Management, you're greeted with a comprehensive table showing every user in your system. Each row tells a story - the email address identifies the user, the admin badge shows their privilege level, the recording count reveals their activity level, and the storage measurement demonstrates their resource consumption.

The search bar at the top responds instantly as you type, filtering the table to help you find specific users quickly. This becomes invaluable as your user base grows beyond what fits on a single screen. The table updates in real-time when you make changes, so you always see the current state of your system.

Each column header except **Actions** is a button. The list is sorted by a column with a click on its header, and the order is reversed with a second click. The sorted column and its direction are marked with an arrow. The list is sorted on the server before it is divided into pages, so the order is that of all users, with or without a search, and a change of the sort returns the list to the first page. Text columns are sorted in ascending order first, without regard to case. Counts, permissions and **Last active** are sorted first with the largest, the enabled or the most recent value at the top. Without a sort the list is in ascending order of ID, and users with equal values are always listed in ascending order of ID. **Recordings** is sorted by the number of recordings and **Storage used** by the bytes in use, the size shown before the quota. The selected sort is remembered in the browser. On a narrow screen, where the table is scrolled sideways, the same choice is offered in a **Sort by** list above the table.

## Adding New Users

Creating a user account starts with clicking the Add User button in the top right corner. The modal that appears asks for the essentials - username, email address, and password. You'll also decide immediately whether this person needs admin privileges, though you can always change this later.

The username becomes their identity within Speakr, appearing in the interface and organizing their recordings. It is 2 to 20 characters long. A new username can contain an `@` only if the username is the email address of the same account. The email address serves dual purposes - it's their login credential and their contact point for any system communications. The password you set is temporary; users should change it immediately after their first login through their [account settings](../user-guide/settings.md). Configure initial [language preferences](../user-guide/settings.md#language-preferences) and [custom prompts](../user-guide/settings.md#prompt-options-tab).

Admin privileges are powerful and should be granted sparingly. Admin users can see and modify all [system settings](system-settings.md), manage other users including other admins, configure [default prompts](prompts.md), and monitor the [vector store](vector-store.md). Most users will never need these capabilities.

### User Permissions

Beyond the admin role, Speakr offers granular per-user permissions that control specific capabilities:

**Public Sharing Permission**: The public sharing icon button (globe icon) in each user's row toggles their ability to create public share links. When enabled (green), the user can generate secure links to share recordings externally with anyone. When disabled (gray), the user can only use internal sharing to share with other Speakr users. This permission is only available if `ENABLE_PUBLIC_SHARING=true` in your environment configuration. When the permission is withdrawn, the existing public links of the user are answered with "not found" until the permission is returned; the links are not deleted.

Use this permission to control external information sharing on a per-user basis. You might grant public sharing to executives, sales groups, or marketing staff who regularly communicate with external stakeholders, while restricting it for users handling sensitive internal data.

**Meeting Bot Permission**: The **Can record meetings with the bot** checkbox in the user edit dialog allows the user to send a bot to a meeting. It is off by default, because each bot uses server resources and records other people, and it has an effect only when a meeting-bot service is set up. See [Meeting bots](meeting-bots.md).

**Voice Identification Permission**: The **Can identify voices through the API** checkbox in the user edit dialog allows the user to create an API token with the `voice` scope and to use it on `POST /api/v1/speakers/identify`. It is off by default, because voice profiles are biometric data, and it has an effect only while the `enable_voice_identify` setting is on. See [Voice identification through the API](system-settings.md#voice-identification-through-the-api).

**Group Creation Permission**: The **Can create groups** checkbox in the user edit dialog allows the user to create groups. It takes effect only while the **permission_create_groups** system setting is `selected`. The checkbox is hidden for site admins, who can always create groups. See [Who Can Create Groups](group-management.md#who-can-create-groups).

### Token Budget Management

Control LLM costs by setting monthly token budgets for individual users. When creating or editing a user, you can specify a monthly token limit that restricts their AI usage.

![User Token Budget](../assets/images/screenshots/admin-token-budgets.png)

**How Token Budgets Work**:

- **Warning at 80%**: Users see a yellow warning indicator when they reach 80% of their monthly budget
- **Blocked at 100%**: Once the budget is exhausted, AI operations (chat, summarization, etc.) are blocked until the next month
- **Budget Reset**: Token counts reset automatically at the start of each calendar month
- **No Limit**: Leave the budget field empty for unlimited usage

Token budgets are set in increments of 10,000 tokens with a minimum of 100,000. The budget covers all AI operations including summarization, chat, title generation, and event extraction. View detailed token usage statistics in the [System Statistics](statistics.md#users) users table.

### Transcription Budget Management

Control transcription costs by setting monthly transcription budgets for individual users. When creating or editing a user, you can specify a monthly limit (in minutes) that restricts their speech-to-text usage.

**How Transcription Budgets Work**:

- **Warning at 80%**: Users see a yellow warning indicator when they reach 80% of their monthly transcription budget
- **Blocked at 100%**: Once the budget is exhausted, new transcriptions are blocked until the next month. A blocked recording is marked failed with the budget message, and the `recording.transcription.failed` webhook and, for users who turned on processing emails, the failure email are sent once
- **Budget Reset**: Transcription minutes reset automatically at the start of each calendar month
- **No Limit**: Leave the budget field empty for unlimited transcription usage

Transcription budgets are set in minutes with a minimum of 10 minutes. The budget covers all transcription operations regardless of which connector is used (OpenAI Whisper, OpenAI Transcribe, or self-hosted ASR). View detailed transcription usage statistics in the [System Statistics](statistics.md#users) users table.

**Cost Tracking**: The system tracks estimated costs based on the transcription connector used:

- **OpenAI Whisper**: $0.006 per minute
- **OpenAI Transcribe**: $0.003-$0.006 per minute depending on model
- **Self-hosted ASR**: $0 (no external API costs)

### Storage Quotas

Set a limit on the space each user has for audio, video and attachments. Set **Storage quota (MB)** when creating or editing a user; leave it empty for no limit. The Edit User dialog and the users table show the storage in use against the quota, and so does the users table in [System Statistics](statistics.md#users).

The quota counts retained audio, video and attachments, including those on archived recordings and recordings protected from auto-deletion. Attachments still count after audio removal. Shared files count only against the recording owner's quota.

**When the quota is reached**:

- **Uploads** from the browser, the API, the share target, the ASR Voice Recorder app and sliced uploads are refused when the file would exceed the quota. The user sees how much is used and how large the file is. The API response is `507` with the code `storage_quota_exceeded`.
- **Recordings made in the app** cannot be started once the quota is reached. With server-side recording (`ENABLE_SERVER_RECORDING_CHUNKS=true`, see [Recording Sessions](recording-sessions.md)), a recording already in progress is always kept, even if the quota is exceeded. This includes a recording sent as one file after its upload to the server was interrupted. Without server-side recording, and for recordings made on the offline recorder page, the finished recording is checked like an upload. If it does not fit, the browser keeps it until there is room, and the processing queue says how much space to free. It is uploaded again when the user deletes recordings, at the next start of Speakr, or with **Upload again**. It is never moved to the Downloads folder unless the user chooses **Save to Downloads**. See [Uploads When the Storage Is Full](../user-guide/recording.md#uploads-when-the-storage-is-full). While the System Setting `disable_browser_recording` is on, no recording is kept over the quota: each one is checked like an upload.
- **The watch folder**: a file that does not fit is left in place, and the user is told once, in their notifications. The file is added on a later scan once there is room.
- **Merging**: to keep the originals with their audio, there must be room for the merged copy. A merge in which the originals are deleted, or kept without their audio, needs room only for what the merged audio is larger than the audio it replaces (the merged audio is encoded at 192 kbps, so it can be larger than originals of a lower bit rate). The size is checked again when the merged audio is made; a merge that does not fit then fails and the originals are kept as they are.

Users see their storage, and the quota when there is one, under **Account → Usage and Limits** and in the header. They free space by removing attachments, removing audio or deleting recordings.

**Default for new accounts**: with the System Setting `default_storage_quota_mb`, every account created afterwards is given a quota (0 means no limit). This default is used for accounts created by an administrator, by registration and by SSO; the quota of an existing account does not change.

**Settings of new accounts**: every new account starts with the defaults of the **User defaults** panel in System Settings: interface theme, color scheme, player position, the three languages, timezone, automatic summaries, automatic speaker labelling and event extraction. When a default is changed, the change can be applied to the accounts that still have the previous default. See [User defaults](system-settings.md#user-defaults).

## Managing Existing Users

Each user row includes action buttons that give you complete control over that account. The edit button opens a modal where you can update their username or email address. This is useful when people change names, switch email providers, or when you need to correct initial entry mistakes.

The admin toggle is perhaps the most powerful single click in the interface. Promoting a user to admin grants them the same administrative capabilities you have, including user management, system settings and the admin tools. It does not grant access to the recordings of other users; see [Access control](privacy.md#access-control). Demoting an admin back to regular user immediately revokes all their administrative capabilities. The system prevents you from removing admin rights from your own account, ensuring you can't accidentally lock yourself out.

The delete button requires careful consideration. Removing a user is permanent and cannot be undone through the interface. All their recordings, notes, and settings will be deleted along with their account. The system asks for confirmation, but once confirmed, the removal is immediate and complete.

On instances that ran an earlier release, the recordings of a deleted user could remain in the database without an owner. These recordings are removed by a daily cleanup; see [Recordings Without an Owner](retention.md#recordings-without-an-owner).

### Approving New Accounts

With `REGISTRATION_REQUIRES_APPROVAL=true` (default `false`), a new account cannot sign in until an administrator approves it. The setting can be set in `.env` or in System Settings (see [Settings That Fall Back to .env](system-settings.md#settings-that-fall-back-to-env)); a value saved in System Settings takes effect at once, without a restart, and the setting is read again for every request. It applies to accounts created through the registration page and to accounts provisioned at the first SSO sign-in (`SSO_AUTO_REGISTER`) or the first LDAP sign-in (`LDAP_AUTO_REGISTER`). Accounts created by an administrator and the first administrator account from `ADMIN_USERNAME`, `ADMIN_EMAIL` and `ADMIN_PASSWORD` are approved at once. Accounts that existed before an upgrade are approved as well, so nobody is locked out by upgrading.

A pending account is shown in the user list with a **Pending approval** badge. The filter above the list can show pending or approved accounts only. To approve an account, use its **Approve** action in the list. To reject an application, delete the account; the person can register again afterwards, and the new account is pending again while the setting is on. While the account is pending and the setting is on, sign-in is refused on the web, by the native API (`POST /api/v1/auth/login` answers `403` with the code `pending_approval`), through SSO and its token exchange, and through LDAP. No session and no API token are issued. Browser sessions and API tokens from before the setting was turned on are refused as well, until the account is approved or the setting is turned off. A refused sign-in is answered with a notice that the account is awaiting administrator approval. An SSO or LDAP sign-in that is refused this way does not link or change an existing account, and does not sync the admin-group rights of the account; after approval, the next sign-in syncs them as usual.

Turning `REGISTRATION_REQUIRES_APPROVAL` off again lifts the block for pending accounts without approving them: they can sign in, but they keep the **Pending approval** badge until an administrator approves them. When the setting is turned on again, every account that is still pending is blocked again, including accounts with an open session or an API token. The administrator who turns the setting on in System Settings is approved at the same time, so that this account is not blocked. The setting can be turned off in System Settings only from a signed-in browser session; a request with an API token is answered with `403` and the code `browser_session_required`. While the setting is on, a pending administrator is not counted as a remaining administrator when the admin right of another administrator is removed. Approving an account through the admin API is recorded as `admin.user.approval_changed`. An approved account cannot be unapproved through the admin API: a request to set `approved` to `false` is answered with `400` and the code `cannot_unapprove_user`. Delete the account to remove its access.

## Monitoring Usage Patterns

The recording count and storage columns reveal how users interact with your Speakr instance. High recording counts might indicate power users who rely heavily on the system, while low counts could suggest users who need training or might not need accounts at all.

In the **Last active** column, the time since the last use of each account is shown, for example "3 hours ago". The full date and time are shown on hover. **Never** is shown for an account that has not been used since the column was introduced. The list can be sorted by this column with a click on the column header. With the first click, the most recently used accounts are listed first. In ascending order, the accounts that were never used are listed first, followed by the accounts with the oldest use, so accounts unused for months are found at the top.

A request from a signed-in browser session or with an API token is counted as use. Requests that are sent on a timer from an open tab are not counted: the notification count, the status of the job queue and of recordings in processing, the renewal of the CSRF token, and the files of the interface. An account with a tab left open is therefore not shown as active. Only the time of the last request is stored, updated at most once every five minutes per account, so the time shown can be up to five minutes behind. No history of requests is kept. The column is visible to site administrators only.

The **View activity** button in the actions of a row opens the [Audit log](audit-log.md) tab with the events of that account: its sign-ins, the recordings it opened, changed, shared or deleted, and the administrative actions that concern it.

Storage consumption tells another important story. Users with disproportionately high storage might be uploading very long recordings, keeping everything indefinitely, or possibly misusing the system. You can adjust [file size limits](system-settings.md#maximum-file-size) and review [chunking settings](../troubleshooting.md#files-over-25mb-fail-with-openai) if needed. This information helps you have informed conversations about resource usage and establish appropriate policies.

Patterns often emerge when you regularly review this data. You might notice seasonal variations in academic settings, project-based spikes in corporate environments, or gradual growth that signals the need for infrastructure expansion.

## Security Implications

Every user account is a potential security vector. Strong passwords are your first defense, but they're not enough alone. Encourage users to use unique passwords, change them regularly, and never share them with others.

Admin accounts require extra vigilance. Each admin can do everything you can do, including creating more admins or deleting all users. Limit admin access to the absolute minimum needed for operations. When someone no longer needs admin privileges, revoke them immediately.

After repeated wrong passwords from one address, password sign-in for that account from that address is refused for a set number of minutes; see [Login Lock](system-settings.md#login-lock). A locked account is shown with a lock icon beside its username, and the lock is ended with **Unlock login** in the Edit User dialog.

Inactive accounts pose particular risks. They might have weak or compromised passwords that no one is monitoring. Regular audits help you identify and remove these vulnerabilities before they become problems.

---

Next: [System Statistics](statistics.md) →