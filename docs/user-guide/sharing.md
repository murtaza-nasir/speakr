---
layout: default
title: Sharing & Collaboration
parent: User Guide
nav_order: 5
---

# Sharing & Collaboration

Speakr offers flexible collaboration options to match your workflow. Share recordings internally with group members for collaborative work, organize access through groups for seamless project management, or create public links for external stakeholders. Each sharing method serves different needs while maintaining security and control over your content.

## Internal Sharing (User-to-User)

Internal sharing enables direct collaboration between users in your Speakr instance. Share recordings one-on-one with family or colleagues, grant precise permissions based on trust levels, and maintain control over who can access your content.

### Understanding Internal Sharing

Unlike public share links that work for anyone with the URL, internal sharing creates secure connections between authenticated users within your Speakr instance. When you share internally, the recipient must log in to access the recording, and their permissions are tracked and enforceable. This makes internal sharing ideal for sensitive content and ongoing collaboration.

### Requirements for Internal Sharing

Your Speakr administrator must enable internal sharing before this feature becomes available. Once enabled, you'll see sharing buttons in the recording detail view. If you don't see these options, contact your administrator about enabling the `ENABLE_INTERNAL_SHARING` feature.

### Sharing a Recording with Another User

![Share modal](../assets/images/screenshots/share-modal.png)

When viewing any recording you own, look for the blue users icon button in the toolbar. Clicking this opens the share modal where you can search for colleagues and configure access permissions.

Type at least two characters of a username to search. Up to ten matching people are listed, by username. People who already have access to the recording are left out, and so is your own account. Your administrator decides who the search finds: everyone, only people in your groups, or nobody. A person the search does not find is found by their full username or full email address. When the search is turned off, the window has one field for the full username or email address.

Before sharing, consider what level of access makes sense for this collaboration. Speakr offers three permission levels that build on each other, letting you grant exactly the access needed without oversharing control.

**View-Only Access** provides the foundation - recipients can read the transcription, review the summary, add their own notes, download attachments, listen to the audio if it hasn't been deleted, and use the AI chat feature to ask questions about the content. They cannot modify anything, ensuring your original content remains intact. This works well when you're distributing information but don't need input or edits.

**Edit Permissions** add the ability to modify the recording's metadata and shared content. Recipients with edit access can change the title, update participant lists, adjust the meeting date and time, modify the shared summary, and add or remove their own tags. However, they still cannot delete the recording or share it with others. A recording with a group tag or in a group folder is shared with the group, so an editor who administers the group also needs re-share permission to add the tag or move the recording. Edit access works well for collaborative documentation where multiple group members contribute context and refinements. Note that all users can maintain their own personal notes regardless of edit permissions.

**Re-share Permissions** grant the highest level of access short of full ownership. Recipients can do everything editors can do, plus share the recording with additional users and manage those shares by revoking access. This creates a chain of trust where you empower certain colleagues to extend access as needed. However, even with re-share permissions, recipients cannot delete the recording - only the original owner can do that.

Some details stay with the owner at every level: the owner's notes, folder, personal tags and flags, the list of other copies of the file, the number of shares and public links, and the hints and prompt variables used for processing. The personal tags a recipient puts on the recording are visible to that recipient only and do not change the owner's exports. They are removed when the share ends. When access ends, a job that the person had started and that has not begun is dropped, and a failed one cannot be retried.

Click a person in the results to select them. Up to 25 people can be selected at a time, and the selected names appear under the search box; the x beside a name removes it from the selection. Check **Allow editing** or **Allow re-sharing** as needed, then click **Share with selected**. Everyone selected receives the same permissions, and nobody is shared with until that button is clicked. The checkboxes keep their state until the share window is closed, so a second group of people can be added with the same permissions. A person who already has access keeps their current permissions. The share takes effect immediately, and the recipient gains access to the recording in their main interface.

When the search is turned off, type one full username or email address and click **Add**.

### Managing Your Shares

The unified share modal shows everyone who has access to a recording, making it easy to track and control sharing. Each entry displays the recipient, their permissions level, and when you granted access. Recipients are shown by name while usernames are visible; with usernames hidden, a person who reshared a recording still sees the names of the people they added, while other recipients appear as User #id. The red user-times icon lets you instantly revoke access when collaboration ends or circumstances change.

To change a person's permissions, click **Change permissions** (the user-gear icon) beside their name, check or clear **Allow editing** and **Allow re-sharing**, and click **Save**. The colored labels (Edit, Reshare, View) show the current permissions and are not buttons. The recording stays in the recipient's list with their personal notes. You can turn on a permission only if you hold it yourself, and only for shares you made. Turning off re-sharing does not remove the shares that person has already made; revoke their access to remove those.

On your own recordings you can also turn off permissions of a share that someone else made, or that a group tag or group folder gives, and revoke it. You cannot turn a permission on for such a share. When you turn off editing for a group admin, editing stays off as long as the tag or folder stays on the recording. To give group members their usual access again, remove the tag and add the tag again, or move the recording out of the folder and back.

Revoking access is immediate. When you revoke someone's access, they lose the ability to view the recording. Their personal notes on it are kept, so if you share it with them again they find their notes as they left them. The voice samples that person saved from the recording by naming its speakers are removed from their voice profiles; the saved speakers and the samples from other recordings are kept.

When you revoke access that a group tag or group folder gave, the access is not given back while the tag or folder stays on the recording, also when the recording is processed again or the shares of the group are synced. To give the access back, share the recording by hand, remove the tag and add the tag again, or move the recording out of the folder and back. The access is also given back when you add another group tag or group folder of the same group.

### Personal Notes on Shared Recordings

One of internal sharing's most powerful features is support for personal notes. When someone shares a recording with you, you can add your own private notes that only you can see. These personal notes never appear to the original owner or other recipients - they're your private space for observations, follow-ups, or context.

**Important: Notes vs. Summaries**

- **Notes**: Always personal and private. Each user (owner and shared recipients) can create their own notes that only they can see. No edit permission is required to add personal notes to a shared recording.
- **Summary**: Shared globally. The recording owner's AI-generated summary is visible to all users who have access to the recording. Only users with edit permission can modify the summary.

This separation means you can freely annotate shared recordings with your own thoughts and action items without cluttering the shared content or requiring special permissions. The owner maintains control over the official summary while everyone can maintain their own personal notes.

Personal notes survive a revocation. If the owner removes your access, you can no longer see the recording, but your personal notes are kept and are there again if the recording is shared with you later.

### Independent Inbox and Favorite Status

Each user maintains their own inbox and favorite status for shared recordings. Your inbox and starred items are completely independent from other users - when you mark a shared recording as read or favorite it, this doesn't affect how it appears to the owner or other recipients. This allows everyone to organize their personal workspace without interfering with collaborators' views.

### Viewing Recordings Shared With You

Recordings that others have shared with you appear in your main recording list with distinctive visual indicators. Shared recordings display with an accent-colored title and a subtle border to make them immediately distinguishable from your own recordings. When you hover over a shared recording, you can see the owner's username (if your administrator has enabled username visibility), so you always know the content source.

The **From others** filter in the sidebar filters your view to show only recordings that others have shared with you. This focused view helps when you need to review collaborative content without distraction from your own recordings.

Your permissions determine what you can do with shared recordings. View-only access means read and listen capabilities, while edit permissions let you contribute to the recording's metadata and shared summary. Regardless of your permission level, you can always add and edit your own personal notes - these are private to you and don't require any special permissions. The interface adapts to your permissions, showing or hiding controls based on your access level.

### Security and Privacy

Internal sharing implements multiple security layers to protect your content. Only authenticated users in your Speakr instance can receive shares - external parties cannot gain access through internal sharing mechanisms. Each share creates a tracked database record that links specific users to specific recordings with defined permissions.

The permission system enforces strict boundaries. View-only recipients cannot accidentally or intentionally modify content. Edit permissions don't include deletion rights, preventing data loss from collaborative editing. Re-share permissions create an audit trail of who granted access to whom, maintaining accountability.

When you delete a recording, all associated shares are automatically removed. Recipients lose access immediately, ensuring that content deletion is complete and final. Similarly, if an administrator disables a user's account, all their shares (both granted and received) become inactive.

### Practical Use Cases

Internal sharing and group features work together to handle different collaboration scenarios. Here's how people actually use them:

### One-on-One Sharing

Share individual recordings with specific people when you need targeted collaboration. Your manager asks about yesterday's client call - share it directly with view access so they can review what was discussed. A colleague missed the group meeting - share it with edit access so they can add their notes and questions. You're working on a project with someone from another department - share relevant recordings as you create them to keep them in the loop.

This works well when the collaboration is temporary or involves people who don't regularly need access to your recordings. You control exactly who sees what, and you can revoke access when the collaboration ends.

### Group-Based Sharing

Groups automate sharing for groups who regularly work together. Create an engineering group and apply group tags to architecture discussions - everyone on the group automatically gets access. Sales group members tag customer calls with group tags so the whole group learns from each interaction. HR group shares interview recordings with all interviewers without manually sharing each one.

Group sharing makes sense when the same group of people consistently needs access to similar content. Set it up once, and recordings flow to the right people automatically. The group structure persists, so new recordings tagged for the group reach all members without additional work.

### Combining Both Approaches

You can use groups for regular collaboration and individual sharing for exceptions. Your engineering group has automatic access to technical discussions through group tags. When a design decision needs executive review, you individually share that specific recording with your VP. The group gets their automated access, and you layer on targeted sharing for special cases.

This combination handles both routine collaboration (groups) and exceptional needs (individual shares) without creating organizational overhead.

### Real-World Scenarios

| Scenario | Approach | Why It Works |
|----------|----------|--------------|
| Family recording memories | Create "Family" group, tag trips and events | Everyone gets access automatically, can add their own notes |
| Book club discussions | Create "Book Club" group with protected tag | Recordings preserved permanently, all members auto-share |
| Work project with 3 people | Share individually with edit access | Temporary collaboration, easy to revoke when project ends |
| Department meetings | Create department group, tag all meetings | New group members get future meetings, not historical ones |
| Client presentations | Individual share with view-only | Controlled access, clients can't accidentally edit |
| Research group | Group with custom 7-year retention | Automatic sharing + compliance with retention policies |
| Daily standups | Group with 14-day retention | Auto-share with group, auto-cleanup of routine recordings |
| Architecture decisions | Engineering group tag, protected from deletion | Technical discussions are shared with the group and kept permanently |
| Sales calls | Group tag with 1-year retention | The sales group can learn from each call, and recordings are deleted after the sales cycle |
| Legal consultations | Group tag with 7-year retention | Recordings are shared with the legal group and deleted after the required period |
| Tabletop role-playing campaign | Group for the players, tag with a recap prompt | Every player can read who said what and the recap of each session |

### Combining with Retention Policies

Group tags can enforce retention policies that match how your group works. Your daily standup group tag auto-deletes recordings after two weeks since they're routine updates. Your architecture decisions group tag protects recordings permanently because those discussions document important choices. Your client calls group tag keeps recordings for one year to match your data retention policy.

This means the same recordings that automatically share with your group also automatically follow the right lifecycle. Tag it once, and both sharing and retention happen correctly.

## Best Practices for Internal Sharing

Share recordings promptly after meetings or discussions while context is fresh. Recipients can review content, add notes, and ask questions through the AI chat while details are still top-of-mind. This immediacy makes collaboration more effective and valuable.

Use view-only access by default, granting edit permissions only when recipients truly need to contribute. This prevents accidental modifications while still enabling information sharing. Reserve re-share permissions for trusted group leads or project managers who need to coordinate access for their groups.

Periodically review your shared recordings to ensure access remains appropriate. Group members change roles, projects end, and sensitive content that once needed sharing might now warrant restricted access. The manage shares interface makes regular audits quick and straightforward.

When collaborating on sensitive content, verify recipient permissions match their role and need. Legal discussions might need view-only access even for close colleagues, while brainstorming sessions benefit from liberal edit permissions. Match permissions to content sensitivity and collaboration needs.

## Public Share Links

Sometimes you need to share a recording with someone who doesn't have a Speakr account - perhaps a client needs to review a meeting, a colleague missed an important discussion, or you want to provide documentation to stakeholders. Speakr's public sharing feature lets you create secure, read-only links to your recordings while maintaining complete control over what information is shared.

### Understanding Public Shares

When you share a recording, Speakr generates a unique, secure link that provides access to that specific recording without requiring the recipient to sign in or have an account. Each share link is cryptographically secure and impossible to guess, ensuring that only people you explicitly share with can access your content.

The sharing system gives you granular control over what recipients can see. You decide whether to include your AI-generated summary, your personal notes, or both. The transcription itself is always included, as it forms the core content of the recording. Recipients get a clean, professional view of your recording without any of the administrative interface or your other recordings. When the administrator has turned on attachments, the files attached to the recording can be included as well.

## Requirements for Sharing

Creating a public link requires public sharing to be turned on by your administrator and your account to have the permission to share publicly. The link must also be an HTTPS link: Speakr checks the scheme of `APP_BASE_URL` when it is set, and otherwise requires the request that creates the link to arrive over HTTPS. A link that would not be an HTTPS link is refused, because it would reach recipients over an unprotected connection.

Speakr does not check that the instance is reachable from the internet when the link is created. Whether a link opens depends on the deployment: the recipient's browser must be able to reach the address in the link. A link from an instance that only a local network can reach works for people on that network and not for anyone outside it. If the instance is not served over HTTPS, the share option is hidden or displays an error explaining that requirement; the API answers `403` with `https_required`.

## Creating a Share Link

Once your instance meets the requirements, sharing a recording takes just a few clicks. While viewing any recording, click the share button in the toolbar to open the sharing modal. Choose what to include on the link.

The "Share summary" option determines whether recipients can see the AI-generated summary of your recording. This is particularly useful when sharing with executives or stakeholders who need a quick overview without reading the entire transcription. The summary provides them with key points, decisions, and action items in a digestible format.

The "Share notes" option controls whether your personal notes are visible. These are the markdown notes you've added to provide context, follow-ups, or additional thoughts about the recording. Consider carefully whether these notes are appropriate for your audience - they might contain internal observations or personal reminders that aren't meant for external viewing.

**Share files, including files added later** is shown when the administrator has turned on attachments and allows files on public links. With this option, anyone with the link can download every [file attached to the recording](transcripts.md#files), including files attached later. The option starts unchecked, and a link created before attachments existed does not include files.

Once you've selected your options, click "Create Share Link" to generate the secure URL. The link appears immediately in the modal, ready to copy to your clipboard. A link created in the web app is not given an expiration of its own: it stays valid until you explicitly revoke it, so recipients can bookmark it for future reference. Integrations can create a link that expires, and a link the web dialog reuses keeps whatever expiration it already had; see below.

### Share Links from Other Tools

Integrations can create, list and revoke share links through the API (see [Share Links](api-reference.md#share-links)) with a token that has the `share` scope. A link created there includes the summary by default and can also include notes and attachments. It can expire after a number of days, but the expiration is applied only when a new link is created: a reused link keeps the expiration it already has, and a request that passes `expires_in_days` without `force_new` changes nothing. An existing link also keeps its settings unless the request asks to change them.

## What Recipients Experience

![Shared Recording View](../assets/images/screenshots/share-link.png)

When someone clicks your share link, they're taken to a streamlined view of your recording designed for easy consumption without distractions. The interface is clean and professional, branded with Speakr but showing only the content you've chosen to share.

At the top of the page, recipients see the recording title prominently displayed along with a note indicating it's a shared recording. The audio player sits just below, providing full playback controls so they can listen to the original recording at their own pace. The player shows the total duration and current position, allowing recipients to navigate to specific moments or replay important sections.

The transcript looks as it does on the recording page: speaker turns in the same colors. A click on a line plays the audio from there. While the audio plays, the playing line is highlighted and kept in view. Scrolling away stops that, so the page does not pull a reader back; the Follow button returns to the playing line. Copy puts the whole transcript on the clipboard.

A long transcript opens at once, because only the part on screen is rendered. For such a transcript the browser's own search would see only that part, so Ctrl+F (or the search button) opens a find bar that searches the whole transcript. Printing the page prints the whole transcript.

The summary and your notes, when shared, each have a tab with a copy button and are shown with their markdown formatting. The files of the recording, when the link includes them, are listed in the **Notes** tab below the notes, with a download link for each file. The list is open when the page loads. A link with files and without notes has a **Files** tab in place of the Notes tab. The page follows the visitor's light or dark system setting, and works on a phone.

At the bottom of the page, recipients see a small footer that reads "Built with Speakr" and links to the Speakr project. This gives your shares a professional appearance while maintaining the focus on your content. The entire experience is read-only - recipients cannot edit anything, cannot access your other recordings, and cannot see any of your account information or settings.

## Managing Your Shared Recordings

![Shared Transcripts](../assets/images/screenshots/settings-shared-transcripts.png)

All your shared recordings are centrally managed through the Shared recordings section in your account settings. This gives you a complete overview of everything you've shared and with whom.

The list has three sections: your public links, the recordings you have shared with other users and groups, and the recordings shared with you. See [Shared Transcripts Tab](settings.md#shared-transcripts-tab). For public links, it shows each recording you've shared, when you created the share link, and what options you selected (summary and/or notes). A public link is answered with "not found" while public sharing is turned off by the administrator, after your permission to share publicly was withdrawn, or after the link expired when it was created with an expiration. The link is kept, and it is served again when sharing is turned on again or the permission is returned; an expired link stays expired. Each entry includes the full share URL that you can copy again if needed - perhaps you've lost the original link or need to reshare with additional people.

You can modify what's included in a share by toggling the summary, notes and files checkboxes directly in this interface. These changes take effect immediately for anyone accessing the link. This is useful when you initially share just the transcription but later decide to include the summary, or when you want to remove notes that are no longer relevant. Turning off files also stops new downloads through file links that were copied earlier. Copies that people have already saved are not affected.

The delete button next to each share instantly revokes access. Once deleted, the share link becomes invalid and anyone trying to access it will see an error message. This gives you complete control over the lifecycle of your shared content.

## Security and Privacy Considerations

Speakr requires HTTPS when a public link is created, so the link is not handed out over an unprotected connection and the address in it starts with `https://`. Opening the link then follows the deployment: the recipient reaches the instance over whatever scheme that address uses, and you should keep the instance on HTTPS so their access is encrypted too.

Each share link contains a cryptographically secure random token that's unique to that specific share. These tokens are generated using security best practices and are long enough to make guessing or brute-force attacks infeasible. Even if someone knows you've shared other recordings, they cannot derive or guess the links to those shares.

It's important to understand that share links don't require authentication - anyone with the link can access the recording. This makes sharing convenient but means you should treat these links with the same care you'd treat sensitive documents. Share them only through secure channels like encrypted email or private messages, never post them publicly, and revoke access when it's no longer needed.

Public opens and audio plays are recorded in the audit log when audit logging is enabled (the default): one row per 30 minutes and event type for each link and visitor, with the share id, the client address (subject to `audit_log_store_ip`) and the user agent. A visitor has no account, so the log does not tell you who they are, and a link forwarded to someone else looks like any other visitor. If you need to know who can read a recording, share it internally with accounts instead of using public links.

## Best Practices for Sharing

When sharing internally within your organization, you can generally include both summaries and notes since colleagues have context about the discussions and need complete information. The notes often contain valuable action items, follow-ups, and clarifications that help group members understand not just what was said, but what needs to happen next.

For external sharing with clients or partners, consider sharing only the summary without your internal notes. The summary provides them with professional, polished takeaways while your notes remain private for internal use. Review the content before sharing to ensure nothing confidential or inappropriate is included.

When sharing for documentation or compliance purposes, focus on the transcription itself as the authoritative record. The word-for-word transcription with timestamps provides an accurate account of what was discussed, while summaries and notes represent interpretations that might not be appropriate for official records.

Always review what you're sharing before sending the link. Once someone has accessed the content, they could save or screenshot it, so revoking the link later won't remove their access to information they've already viewed. If you realize you've shared something inappropriate, revoke the link immediately to prevent further access, but assume that previous viewers may have retained the information.

## Common Sharing Scenarios

Meeting participants often appreciate receiving a share link after important discussions. Include both the summary and notes to give them a complete picture of decisions made and actions required. This is especially valuable for participants who may have missed parts of the meeting or need to review specific details.

When updating clients on project progress, share recordings of internal discussions with summaries but without internal notes. This gives them transparency into your process and decisions while maintaining appropriate boundaries about internal deliberations.

For training and onboarding, shared recordings become valuable learning resources. New group members can listen to past discussions to understand project history, decision rationale, and group dynamics. Include comprehensive notes to provide context that might not be obvious from the transcription alone.

Legal and compliance groups may require unedited transcriptions of important conversations. In these cases, share only the transcription without summaries or notes that could be seen as interpretation or editorial commentary. The raw transcription provides an objective record of what was said.

## Limitations and Considerations

Share links are designed for occasional sharing with individuals or small groups, not for mass distribution or public posting. The system isn't optimized for hundreds of concurrent viewers, and publicly posted links could expose sensitive information to unintended audiences.

Share links created in the web app don't expire automatically. A link created through API v1 can be given an expiration (`expires_in_days`); the expiration is set only when a new link is created. The web dialog reuses the existing link for a recording, so a link first created through the API keeps the expiration it was given. A request without `force_new` reuses the existing link and leaves its expiration unchanged, so a link with a different expiration requires a new link; the earlier link keeps its own expiry and continues to work until it expires or is revoked. A public link remains valid until it is revoked or expires, so you should periodically review your shared recordings and remove access to those no longer needed.

The sharing feature creates links only over HTTPS connections for security reasons. If you're running Speakr on a local network without SSL certificates, you won't be able to create share links. This is a deliberate security measure to prevent sensitive recordings from being shared over unencrypted connections. Whether a recipient can open a created link still depends on their network access to the deployment.

Recipients need a modern web browser to view shared recordings. The audio player and transcription display require JavaScript and HTML5 support. While this covers the vast majority of users, recipients using very old browsers or restrictive corporate environments might experience issues.