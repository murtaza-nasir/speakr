---
layout: default
title: Group Collaboration
parent: User Guide
nav_order: 6
---

# Group Collaboration

Groups transform how groups work together in Speakr, enabling seamless collaboration without manual sharing overhead. When your organization uses groups, recordings automatically reach the right people at the right time, eliminating the tedious process of individually sharing each conversation with every relevant group member.

## Understanding Groups

Groups in Speakr are organized groups of users who regularly need access to the same recordings. Unlike individual sharing where you manually grant access user-by-user, groups use smart tags that automatically share content with all group members when applied. This automation makes groups perfect for departments, project groups, or any collection of people who work together regularly.

Your administrator creates and manages groups through the admin dashboard. Your administrator can also allow some or all users to create groups; see [Creating a Group](#creating-a-group). Once you're added to a group, you gain access to group-specific tags and automatically receive recordings when teammates apply group tags. This creates a collaborative space where everyone stays informed without constant manual intervention.

Groups work alongside personal organization tools. Your personal tags remain private and independent, while group tags create shared context. You can combine both - use personal tags for your workflow organization and group tags for automatic collaboration, creating a system that serves both individual and group needs.

## Group Tags

Group tags are the engine that powers group collaboration. They look and work like regular tags but carry special automatic sharing capabilities. When anyone applies a group tag to a recording, every group member instantly gains access without additional steps.

### Recognizing Group Tags

Group tags display with a distinctive users icon (👥) throughout the Speakr interface, making them immediately identifiable. Whether you're browsing the tag selector, viewing a recording's tags, or managing tags in settings, the users icon clearly marks group versus personal tags.

In your tag management interface, group tags show the group name and cannot be deleted by regular users. Only group admins can create or remove group tags, ensuring centralized control over group-wide organizational systems. This prevents confusion where different group members create conflicting organizational structures.

### Applying Group Tags

Applying a group tag works exactly like applying a personal tag - open a recording, click the tags button, and select from your available tags. The difference happens behind the scenes: the moment you apply a group tag, Speakr automatically creates internal shares for every group member.

This automatic sharing grants group members access according to their role: group admins get view and edit access, other members get view (read) access. A group admin with whom the owner had already shared the recording by hand keeps the permissions of that share. Admins can read transcriptions and summaries, listen to audio, modify notes and metadata, and add their own tags. However, even with edit access, only the recording's original owner can delete it. This balance enables collaboration while protecting content ownership.

The automatic sharing is intelligent. If a group member already has access through a previous share, Speakr doesn't create duplicates. If someone is added to the group later, they don't automatically gain access to old recordings - only recordings tagged after they join. This prevents retroactive access leakage while maintaining security.

A group admin can also change the group of a tag that is already on recordings: turn a personal tag into a group tag, move a group tag to another group, or turn it back into a personal tag. Only the person who created the group tag can turn it back into a personal tag. The same rule applies to group folders. The members of the previous group lose the access they had through the tag, and the completed recordings that carry the tag are shared with the new group's members as the tag's sharing settings say. A share made by hand stays, and so does access a member still has through another group tag or a group folder. Making a tag a group tag requires admin rights in the new group, and each recording that carries it must allow the group tag: on another user's recording, you need edit access and re-share permission.

A group admin can also change a tag's sharing settings while the group stays the same. A setting that is turned on applies to the group admin's own recordings at once, and to recordings tagged from then on. A recording of another user that already has the tag is shared as the settings were when the tag was added. For the current settings to apply, the owner of the recording removes the tag and adds the tag again. Turning on **Share tagged recordings with all group members** shares the group admin's own completed recordings that carry the tag with every member. Turning it off, or keeping only **Share tagged recordings with group admins**, ends the access the tag gave to the members it no longer includes, and turning off both settings ends all access the tag gave, for the recordings of every owner. When the setting is turned on again, those recordings are shared as they were before. Widening the setting from group admins to all members adds the members who had no access. Recordings that are still processing are shared when processing completes. A share made by hand and access through another group tag or group folder stay. With **Share tagged recordings with group admins** only, an admin who becomes a regular member loses the access the tag gave. The same rules hold for group folders, except that the recordings in a folder are shared whatever their processing status, and only the folder's own recordings count: a subfolder has its own group and settings. For a folder, the settings count as they were when the recording was put in the folder.

API v1 accepts the same changes on `PUT /api/v1/tags/{id}` and `PATCH /api/v1/folders/{id}`, with the same rules. A change that shares recordings requires a token with the `share` scope.

### Using Group Tags Effectively

Apply group tags immediately after important meetings or discussions to ensure group-wide visibility while context is fresh. This creates a shared understanding quickly, letting everyone review content and add notes while details are clear. Prompt tagging turns recordings from individual resources into group knowledge.

Combine group tags with personal tags for powerful organization. Use group tags to identify the audience (which group needs access) and personal tags for workflow status or content type. For example, tag a recording with both the "Engineering" group tag and your personal "Action Required" tag. The group tag shares with colleagues, while your personal tag tracks your follow-ups.

When recordings touch multiple groups, you can apply multiple group tags. Each group tag grants access to its respective group members, creating overlapping access that matches cross-functional work. Be thoughtful with multi-group tagging - ensure all tagged groups actually need access to avoid overcommunicating.

On a recording of another user, a group admin needs edit access and re-share permission to apply a group tag, since a recording with a group tag is shared with the group. Without re-share permission, a tag of the group can be applied only when the group already has the recording as widely through another tag or folder of the group.

### Group Tag Features

Some group tags carry special capabilities beyond basic sharing. Your administrator might configure group tags with custom retention policies that override global deletion rules. A "Legal Records" group tag might preserve recordings for seven years, while a "Daily Stand-ups" tag might auto-delete after two weeks. These tag-specific retention policies happen automatically - you just apply the tag and the system enforces the appropriate lifecycle.

Protected group tags prevent automatic deletion entirely, regardless of age. Recordings with protected tags are never auto-deleted, making them perfect for compliance requirements, important decisions, or reference material. The protection lasts until the tag is removed, ensuring critical content remains accessible.

Only a tag that the recording's owner applied sets a retention period or protection. When another person applies a group tag, the recording is shared but its retention is unchanged. Only the owner can remove a tag that sets a retention period or protects the recording. For a group tag applied before version 0.12.12, there is no record of who applied the tag. With version 0.12.13, such a tag is treated as applied by the owner, unless another person may have had edit access to the recording at that time. In that case the retention period of the tag can only lengthen how long the recording is kept, and its deletion protection still applies. For the full effect of the tag, the owner can remove the tag and add it again.

Group tags can also include custom AI prompts that generate specialized summaries. When you apply a tag with a custom prompt, reprocessing the summary uses that prompt instead of your default. This lets different types of group content receive appropriate AI treatment - technical reviews get detailed technical summaries, while executive briefings get high-level overviews.

## Working with Group Recordings

Recordings shared via group tags appear in your main interface alongside your own recordings. Clear visual indicators help distinguish content sources and access levels, so you always know what you're looking at and what you can do with it.

### Identifying Group Content

The recording cards show one combined sharing badge whose icons communicate status at a glance: a down arrow when someone shared the recording with you, a users icon when it has group tags, an up arrow when you shared it out, and a globe when it has public links. Hovering the badge names the owner in its tooltip while usernames are visible; with usernames hidden the tooltip falls back to "Unknown".

Group tags themselves appear on recording cards, each marked with the users icon. When you see multiple tags on a recording, the icon helps identify which are group-wide (accessible to all group members) versus personal tags (visible only to the owner).

The **From others** filter in the sidebar isolates recordings others have shared with you, including those shared via group tags. This filtered view helps focus on collaborative content when you need to review group discussions without distraction from your personal recordings.

### Your Permissions on Group Recordings

As a group member, you receive read access to recordings with group tags; group admins also receive edit permissions on them. With edit access, you can modify the title to add clarity, update the participant list with correct names, adjust the meeting date if needed, add your own personal notes, and add tags for better organization.

Your edit capabilities come with important limitations. You cannot delete group recordings even with edit access - only the original owner can delete content. This prevents accidental data loss while enabling collaborative enhancement. You also cannot share group recordings with users outside the group without re-share permissions, which are typically reserved for group administrators.

### Personal Notes on Group Recordings

When you access a group recording, you can add personal notes that remain completely private. These personal notes never appear to the recording owner or other group members - they're your private space for observations, follow-ups, questions, or action items.

Personal notes are kept when your access to the recording ends, for example when you leave the group. They cannot be seen while you have no access, and they are shown again if you get access to the recording again.

Use personal notes to track what matters to you. There are no shared notes for recipients: the recording's own notes belong to its owner, while your personal notes capture your specific perspective, tasks, or concerns and stay invisible to the owner and other recipients.

## Group Membership

Your group membership determines which group tags you can see and which recordings you automatically receive when teammates tag content. Group administrators can adjust membership as projects and roles evolve.

### Creating a Group

If your administrator allows you to create groups, **Group Management** appears in your account menu, and the **Create group** button appears on that page. Enter a name and an optional description. Group names are unique across the instance, ignoring case, so a name that is already in use is refused.

You become the group admin of a group you create. You can rename it, add and remove members, change their roles, and manage its tags and folders. You can also delete the group while you are one of its group admins. Other group admins of the group cannot delete it; a site admin can.

### Joining a Group

Group membership is managed by site admins and group admins. When you're added to a group, you immediately gain access to that group's tags and can apply them to your recordings. You also begin receiving recordings when teammates use group tags going forward.

New group membership doesn't grant retroactive access. If a group has been using group tags before you joined, you won't automatically see older group-tagged recordings. This prevents information leakage and maintains security. Group admins can manually share historical recordings if needed.

### Group Roles

Groups have two roles that determine capabilities within the group structure. Regular members can use group tags on their recordings and access recordings tagged by others. They see group content, contribute their recordings to the group space, and participate in collaborative discussions.

Group admins have additional responsibilities. They can add or remove group members, promoting collaboration flexibility. They can create new group tags with custom settings, defining the organizational structure for group content. They can modify or delete existing group tags, maintaining the group's tag taxonomy as needs evolve. For administrators, group admins can access a limited version of the admin dashboard focused solely on group management.

### Leaving Groups

When you leave a group (either voluntarily or through admin action), several things happen automatically. You lose access to group tags, so they disappear from your tag selectors. Your access through the group ends: recordings shared with you through the group's tags and folders stop being accessible, and you won't receive new group recordings going forward. Access you have through a share made by hand, or through another group, stays. Any personal notes you created on group recordings are preserved if you retain access through other sharing mechanisms.

## Group Administration for Group Admins

If you're a group admin rather than a regular member, you have access to group management capabilities through a special admin interface. This limited admin dashboard focuses exclusively on group management without exposing system-wide administrative features.

### Accessing Group Management

Group admins, and users who are allowed to create groups, see a "Group Management" link in their account menu, replacing the regular admin link. Clicking this takes you to a focused interface showing only groups you administer. You cannot see or manage other groups, maintaining security boundaries between different group administrators.

The group management interface lets you view group members with their roles, add new members from your organization, change member roles between admin and regular member, remove members who no longer need access, and manage group tags including retention and protection settings.

### Managing Group Members

Adding members to your group makes them immediately eligible to receive group-tagged recordings. Enter the exact username or the exact email address of the person, select their initial role, and add them. The page does not list or search other users, so you need to know the username or email address of the person to add. They gain access to group tags right away and will receive future group recordings.

Changing roles between member and admin adjusts capabilities. Promoting a member to admin grants them group management abilities, useful for distributing administrative workload. Demoting an admin to member removes management capabilities while preserving their group access.

Removing members ends the access the group's tags and folders gave them, including recordings they already received through the group, and new group tags will not share with them anymore. A share the owner made by hand stays, as does access through another group.

### Creating and Managing Group Tags

Group tags are your group's organizational vocabulary. Create tags that match how your group thinks about content - project names, content types, meeting categories, or whatever organizational scheme makes sense for your work.

When creating group tags, you can set custom retention periods that override global settings. This lets your group manage content lifecycle based on group-specific requirements. Legal groups might set long retention, while operations groups might prefer shorter retention for routine recordings.

Protection flags prevent automatic deletion entirely. Use protection for recordings that must be kept permanently - compliance records, critical decisions, reference materials. Protected tags ensure content survives regardless of age or global retention policies.

### Syncing Group Shares

If your group started using group tags before automatic sharing was fully implemented, you might have tagged recordings that didn't automatically share with current group members. The "Sync group shares" feature retroactively applies automatic sharing to existing group-tagged recordings.

This sync operation runs through all recordings with your group's tags and creates internal shares for current group members who don't already have access. A recording is shared as the tag's settings were when the tag was added, so a setting turned on later does not share earlier recordings of other users. It's a one-time operation that brings historical content into alignment with current group membership, useful after enabling new group features or fixing configuration issues.

## Best Practices for Group Collaboration

Start using group tags from the beginning of projects or group formation. This builds a complete record of group discussions from inception, creating valuable historical context. Retroactively organizing recordings is possible but more tedious than tagging promptly.

Establish group conventions for when to use group tags versus individual sharing. Some content naturally belongs to the whole group, while other recordings might be relevant to specific individuals. Clear guidelines prevent over-sharing while ensuring important information reaches everyone who needs it.

Use descriptive group tag names that clearly communicate content type or purpose. Names like "Sprint Planning" or "Customer Feedback" immediately convey content without requiring detective work. Avoid generic tags like "Important" or "Misc" that don't add meaningful organization.

Review group tags periodically with your group admin to ensure they remain relevant. Projects end, organizational structures change, and tag systems that once made sense can become outdated. Regular maintenance keeps group organization clean and useful.

Add context and corrections to your personal notes; the recording's own notes are the owner's alone, so nothing you write there reaches other members. If the context matters to the group, raise it with the owner so it lands in the recording itself.

Use personal notes liberally for your individual tracking needs. Don't worry about perfect notes since only you see them. Personal notes are your space for rough thoughts, action items, questions, and observations.

## Groups on the Ask Ambrose page

When your instance has library search enabled, group tags appear in the filters of the [Ask Ambrose](inquire-mode.md) page (formerly Inquire), so you can limit a question to one group. Search for "budget discussion" and filter to just your project group, finding relevant conversations without noise from other groups.

Recordings shared through group tags are included when you ask Ambrose about your library. This means semantic search spans both your personal recordings and group content, creating a comprehensive knowledge base. The AI understands context across all accessible recordings, providing better answers by drawing on collective group knowledge.

Your personal notes on group recordings remain private on the Ask Ambrose page as well. When semantic search uses a group recording to answer questions, it draws on the transcription and, for recordings you own, their notes, but never exposes your personal annotations. This maintains the privacy boundary while enabling powerful group-wide search.

---

Ready to start collaborating? If you're not yet part of any groups, contact your administrator about joining relevant groups. If you're a group admin, learn more in the [Group Management](../admin-guide/group-management.md) guide.

Return to [User Guide](index.md) →
