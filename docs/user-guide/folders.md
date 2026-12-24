# Folders

Folders provide a simple way to organize your recordings into logical groups. Unlike tags which can be applied multiple times to categorize content, each recording belongs to exactly one folder (or no folder). Think of folders like directories on your computer - a clean, hierarchical way to keep related recordings together.

## Enabling Folders

Folders are disabled by default. An administrator must enable the feature before users can create and use folders.

**For Administrators:**

1. Go to Admin Panel → System Settings
2. Find the `enable_folders` setting and set it to `true`
3. Save changes

Once enabled, all users will see folder management options in their Account Settings and folder selectors throughout the interface.

## Creating Folders

Access folder management from **Account Settings → Tags & folders** tab, **Folders** subtab.

Click **Create folder** to add a new folder. Each folder has:

- **Name** - A short, descriptive name (required)
- **Color** - Visual identifier shown on folder pills and in the sidebar

### Folder Settings

Each folder can have custom settings that apply to recordings placed in it:

| Setting | Description |
|---------|-------------|
| **Custom prompt** | AI summarization instructions specific to this folder. May include `{{name}}` placeholders that are filled at upload time — see [Prompt Variables](settings.md#prompt-variables) |
| **Title prompt** | Instructions for the AI-generated titles of recordings in this folder. A tag's title prompt takes priority; see [Title Prompt](settings.md#title-prompt) |
| **Default language** | Transcription language for new recordings |
| **Default transcription model** | Transcription model for recordings in this folder, chosen from the models an administrator has made visible in the Transcription models section of the admin settings |
| **Min/Max Speakers** | Speaker count hints for ASR diarization |
| **Hotwords** | Comma-separated vocabulary hints for transcription accuracy |
| **Initial prompt** | Context description to guide transcription |
| **Protection** | Exempts the folder's recordings from auto-deletion, also while folders are turned off |

A folder retention period is not offered in the folder settings: auto-deletion does not apply it yet, and it uses the global period and tag periods only. The API stores a value sent as `retention_days`, and saving a folder in the web app leaves it as it is.

These settings work like tag settings - when you add a recording to a folder, the folder's custom prompt and ASR settings are applied during processing. Tag-level defaults take precedence over folder-level defaults; per-upload selections take precedence over both.

### Nested Folders

A folder can sit inside another folder. To create a subfolder:

1. Open **Account Settings → Tags & folders → Folders** and click **Create folder**, or click the edit button on an existing folder
2. Choose the folder it belongs in under **Parent folder**; **None (top level)** keeps it at the top
3. Save the folder

The **Parent folder** field appears once there is a folder it could go into. For a group folder, choose the group on the **Sharing** tab first: the list then shows only that group's folders. When you edit a folder, the folder itself and its own subfolders are left out of the list.

Subfolders appear right after their parent. In the sidebar folder selector and the other folder dropdowns, a subfolder shows its full path, such as `Projects / Alpha / 2026`; in the folder menu of a recording and in **Move to folder** it is indented under its parent. In Account Settings each subfolder's card shows the names of the folders above it. Through the API, set `parent_id` when you create or update a folder (see [Folders in the API reference](api-reference.md#create-folder)).

- **Same scope** - A personal folder can only sit inside another of your personal folders, and a group folder only inside a folder of the same group
- **No loops** - A folder cannot be moved inside itself or inside one of its own subfolders
- **Deleting a parent** - Its subfolders move up one level, to the deleted folder's parent; their own subfolders stay where they are
- **Changing a group** - A folder that has subfolders keeps its group; move the subfolders out first
- **Names** - The existing name rules apply across all levels, so two parents cannot each hold a subfolder with the same name
- **Counts** - `recording_count` counts only the recordings directly in a folder; the folder endpoints also return `total_recording_count`, which adds the recordings in all subfolders

Existing folders become top-level folders when you upgrade.

## Using Folders

### Sidebar Folder Selector

The sidebar includes a folder dropdown at the top. Use it to:

- **Filter by folder** - Select a folder to show only recordings in that folder
- **View all recordings** - Select "All folders" to see everything
- **View unfiled** - Select "No folder" to see recordings not in any folder
- **Include subfolders** - When the selected folder has subfolders, tick **Include subfolders** below the selector to list their recordings too; it is off by default

### Moving Recordings to Folders

There are several ways to assign recordings to folders:

1. **During upload** - Select a folder before uploading
2. **From recording detail** - Use the folder selector in the recording header
3. **Bulk operations** - Select multiple recordings and use the folder action

### Folder Pills

Recordings display a small colored pill showing their folder name. This appears in:

- The sidebar recording list
- The recording detail header
- Search results

In the sidebar list, clicking the pill of a folder you own filters the list to that folder. A pill for a folder that granted you access to someone else's recording is not clickable, and neither is the pill in the detail metadata strip.

### Title Bar Icon

There is no folder icon next to the recording title. The folder control is one of the recording actions in the header; it opens the menu for assigning the recording to a folder.

## Group Folders

If your organization uses groups, folders can be group-scoped:

- **Personal folders** - Visible only to you
- **Group folders** - Shared with all group members

Group folders work like group tags with auto-sharing:

| Setting | Description |
|---------|-------------|
| **Auto-share with group members** | Automatically share recordings with group members when moved to this folder |
| **Share with group admins** | Also share with group administrators |

When you move a recording to a group folder with auto-share enabled, all group members receive access automatically.

These shares last as long as the recording stays in the folder. When you move the recording out of the folder, delete the folder, or move the folder to another group, or when the group is deleted, the members lose the access they had through the folder. When you move the folder to another group, the recordings in it are shared with the new group's members as the folder's settings say. A member keeps access they still have through a group tag on the recording, and a share you made by hand. A member who leaves the group loses the access they had through the group's folders and tags. Their personal notes are kept and return if the recording is shared with them again.

A sharing setting that you turn on applies to your own recordings in the folder, whatever their processing status, and to recordings put in the folder from then on. A recording of another user that is already in the folder keeps the settings that applied when it was put there; for the current settings to apply, the owner moves the recording out of the folder and back. When you turn a setting off, members it leaves out lose the access the folder gave them, on every recording in it. When you turn the setting on again, each recording is shared as before. The change covers the folder's own recordings; a subfolder keeps its own settings. When a group folder is made personal, recordings of other users leave it and are then in no folder. Moving a folder to a group requires admin rights in that group, and edit access and re-share permission on every recording in the folder that is owned by another user.

On a recording that another user shared with you, you need edit access, re-share permission and admin rights in the group to move it into a group folder. You can take it out only of a folder of a group you administer. A move that would start or end the folder's protection from deletion is left to the owner. The owner can always move the recording.

## Folders vs Tags

Both folders and tags help organize recordings, but they serve different purposes:

| Aspect | Folders | Tags |
|--------|---------|------|
| **Assignment** | One folder per recording | Multiple tags per recording |
| **Purpose** | Primary organization | Categorization and filtering |
| **Hierarchy** | Folders can contain subfolders | Flat list |
| **Settings** | Custom prompt, ASR, deletion protection | Custom prompt, ASR, deletion protection |
| **Visual** | Pill badge, sidebar filter | Colored badges |

**Use folders for:** Project-based organization, client separation, meeting types

**Use tags for:** Cross-cutting concerns, status tracking, topic categorization

You can use both together - put a recording in the "Client A" folder and tag it with "Action Items" and "Follow-up Needed".

## Best Practices

### Naming Conventions

Choose clear, consistent folder names:

- **By project:** "Website Redesign", "Q1 Planning", "Product Launch"
- **By client:** "Acme Corp", "Beta Inc", "Gamma LLC"
- **By type:** "Team Standups", "Client Calls", "Interviews"

### Folder Prompts

Use folder-specific prompts for consistent summaries:

```
For client meetings, create a summary with:
- Discussion topics
- Client requests and concerns
- Commitments made
- Next steps with owners
```

### Retention Strategies

Folder retention periods are stored but not applied yet. Retention periods come from the global setting and from tags; a folder can protect its recordings from auto-deletion:

- **Compliance recordings:** A folder with protection enabled
- **Routine meetings:** A tag with a short retention period
- **Long-lived references:** A tag with a long retention period, or protection

---

Next: [Tags](settings.md#tag-management-tab) →
