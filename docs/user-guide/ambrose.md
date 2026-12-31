---
layout: default
title: Ambrose
parent: User Guide
nav_order: 4
---

# Ambrose

Ambrose is the assistant in Speakr. You can ask it questions in two places:

- **The recording chat**: questions about the recording you have open. It opens with the round button at the bottom right of a recording, or with the Ambrose tab on a phone.
- **The Ask page**: questions about all your recordings at once, or about the recordings that match a set of filters. It opens with **Ask Ambrose** in the header. See [Ask Ambrose](inquire-mode.md).

Answers cite the transcript, so you can check each statement against what was said.

## Renaming the assistant

Ambrose is the default name. To use another name, go to Account → Preferences → **Assistant** and type the new name (see [Settings](settings.md#assistant)). The name appears in the recording chat, on the Ask page, on the header button and in the monogram, which shows its first letter. Leave the field empty to go back to Ambrose. This guide uses the default name.

## The recording chat

The header of the chat shows the monogram, the name and a scope chip reading **This recording**. Type a question in the box marked "Ask Ambrose" and press Enter to send it. For a new line, press Ctrl+Enter.

![The recording chat: a question about offline mode, an answer with numbered citations, the Sources list with times and speakers, and the retention line under the chat box](../assets/images/screenshots/ambrose-recording-chat.png)

Ambrose answers from the full transcript of the recording, its participants and your notes on it. Earlier questions in the chat are kept in mind, so you can ask follow-up questions such as "What solutions were proposed?" after a question about the budget.

For tips on questions and for the export buttons, see [Ask Ambrose about a recording](transcripts.md#ask-ambrose-about-a-recording).

### Chats per recording

Each recording has its own chats. When you open another recording, its chat is shown, and the chat of the first recording is still there when you come back.

#### Saved chats

With saved chats, the chats of a recording are kept in your account and can be opened after a reload, in another tab or on another device. Saved chats are available when your administrator has turned on the feature and **Keep chat history** is on under Account → Preferences (see [Settings](settings.md#saved-chats)). Other people with access to a recording do not see your chats.

- To open the list of chats, select **Chats** (the clock button in the chat header). Chats can be searched by title and by the text of their messages.
- To start an empty chat, select **New chat** (the plus button). The chat is saved with your first question.
- The title is the first question. Use the menu of a chat to rename, pin or delete the chat. Pinned chats are at the top of the list, and are also removed at the end of the retention period.
- An answer is completed also when you open another chat or another recording. To end an answer, select **Stop**. The text received so far is kept.
- A question that did not reach the server is marked "Not sent" and has a **Retry** button. **Retry** is also shown under an answer that failed.
- Text that you typed and did not send is kept in the browser tab, separately for each chat.
- In a long chat, use **Load earlier messages** at the top. The downloads and **Save chat as note** always contain the whole chat.

You can continue a chat after the transcript was corrected, trimmed or transcribed again. New answers are based on the current transcript. A note about the change is shown in the chat, and the sources of earlier answers are marked "Earlier transcript", because their quotes and times may not match any more. The note is not shown when only speaker names were changed.

The number of days that chats are kept is shown under the chat box. By default, up to 20 chats are kept for each recording. When this limit is reached, delete a chat before you start another one. The chats of a recording are also deleted with the recording, and when a share with you ends.

#### Import from the tab

Chats that you had in the browser tab before saved chats were turned on can be moved to your account. When you open a recording, you are asked once whether to save these chats. With **Keep in this tab**, the chats stay in the tab: **Open the chat in this tab** and **Import from this tab** are then shown in the list of chats. Unfinished answers and chats about incognito recordings are not imported. The import will be removed in a later release.

#### Chats in the tab

When saved chats are off, or when you turned **Keep chat history** off, chats are kept in the browser tab instead.

- Chats are kept in the browser tab. They survive a page reload and are removed when you close the tab. The line "Chats are kept until you close this tab." under the chat box is a reminder.
- Up to 20 recordings keep a chat. When a 21st recording gets one, the least recently used idle chat is removed; the chat on screen and a chat that is still answering are never removed.
- A small chat icon on a recording's row in the sidebar marks a recording with a chat in this tab. Empty chats and incognito recordings have no icon.
- You can open another recording while an answer is still arriving. The answer goes on in the chat of its own recording, and the chat icon on that recording's row pulses while Ambrose is answering.
- When the answer is ready, a short message with the name of the recording appears, such as "Ambrose answered in Weekly sync". Click the message to open that recording. If Ambrose could not answer, the message reads "Ambrose couldn't answer in" and the name.

![The recording list in the sidebar, with the chat icon on the rows of two recordings that have a chat in this tab](../assets/images/screenshots/ambrose-chat-mark.png)

Download the chat or save it as a note before you close the tab if you want to keep it.

### Saving a chat as a note

To keep a chat after the tab is closed, save it to the notes of the recording. Select the note icon at the top of the chat to save the whole chat, or the note icon under an answer to save that answer and its question.

In the dialog, choose where the text is added: at the end of your notes, at the start, or in place of them. Replaced notes can be restored only on your own recordings, and only if [version history](transcripts.md#version-history) is on.

On a recording shared with you, the text is saved to your personal notes, which the owner cannot see. On your own recording, the notes are also shown on a [public link](sharing.md) if **Share notes** is on for that link.

Model reasoning and failed answers are not saved. The notes of a recording can have up to 200,000 characters. Chats of incognito recordings cannot be saved.

### Incognito recordings

An incognito recording has a chat as well, with these differences:

- The chat is never stored. It is not saved to your account even when saved chats are on, the Chats button is hidden, and the chat is removed when you open another recording or close the tab.
- Ambrose answers from the transcript of the incognito recording only. It does not search your other recordings.
- An answer can be copied but not downloaded or saved as a note: these buttons are not shown for an incognito recording.

## Citations

Ambrose supports statements with citations, shown as small numbers in the answer.

- **In the recording chat**, each number stands for a passage of the transcript. Click a number to play the recording from that moment. Below the answer, a **Sources** list gives each number with its time, its speaker and the quoted words. Click the time to play from there. When the quoted words are not in the cited passage, the source is marked "Quote not found in the transcript".
- **Citations of other recordings** are links such as "2 @ 14:05". Click a link to open that recording at that moment. In the Sources list, click a title to open its recording.

The numbers stay the same for the whole chat, so a follow-up such as "tell me more about 3" refers to the source you saw.

When an answer has more than three sources, the list is folded into **Sources (n)**. Click it to open the list.

## What Ambrose can search

On the Ask page, and in the recording chat when your administrator has turned on the agent, Ambrose can look through your library before it answers. Each step is shown while Ambrose works, for example "Searching for “budget”".

![The Ask Ambrose page with the steps of an answer expanded: one search and two transcripts read, then the answer with numbered citations and its sources](../assets/images/screenshots/inquire-agent-activity.png)

Ambrose can:

| Search | What it does |
|--------|--------------|
| Text | Find exact words, names, numbers and phrases in transcripts and titles, and in summaries and your notes when Ambrose may read them |
| Meaning | Find passages about a topic, even when other words were used, such as "cost overruns" for a question about budget concerns |
| Tags and folders | Limit a search or a list of recordings to some tags or folders; a folder includes its subfolders |
| Similar recordings | Rank the recordings most like one recording, by shared speakers, shared tags, folder, date and content |
| People | Find a person in your speaker profiles and among the participants of your recordings, by a first name, a surname, an email or another spelling, and list every name the person appears under |
| Transcripts | Read a whole transcript, part by part |
| Recording details | Read the title, date, participants, duration, tags and folder of a recording |
| Summaries | Read the summary of a recording, when summaries are allowed |
| Notes | Read your own notes on a recording, when notes are allowed |

Under Account → Prompt options → **What Ambrose can read**, you choose whether Ambrose may read summaries and your notes when it searches (see [Settings](settings.md#what-ambrose-can-read)). Transcripts are always available. Only your own notes are used, never the notes of other people on recordings shared with you.

Ambrose searches only the recordings you can open. On the Ask page, the filters set the limit: Ambrose can narrow a search within them and cannot go beyond them. In the recording chat, Ambrose uses the other recordings only when a question needs them, for example "Did we discuss this anywhere else?".

When the agent is off, Ambrose answers from the open recording only in the recording chat, and from one search of your library on the Ask page.

### Counting words and phrases

You can ask how many times a word or phrase was said, and by whom, for example "How many times was Bay 7 mentioned, and who mentioned it?". The words are counted in the transcripts. The answer contains the total, the number for each speaker and the number for each recording.

Only the exact words are counted, in upper or lower case. "Bay 7" is not counted in "Bay 70", and "bay seven" is a separate phrase. Words that were transcribed wrongly are missing from the total. When a word appears in more than 500 recordings, only the 500 newest are counted, and Ambrose is instructed to mention this limit. For a complete count, choose a narrower date range, a tag or a folder.

### Asking about a person

You can name a person the way you know them. In the recording chat, a first name, a surname or another spelling of a name (Mohammad, Mohammed or Muhammad) is matched to the participants of the open recording, and the answer says in a few words which participant was taken. When two participants fit equally, Ambrose asks which one you mean.

Searches of your library cover every name a person appears under. Those names come from your speaker profiles: the name, the other names and the email of each profile, and the names in the participant lists of your recordings. To connect a full name with the short name used in your recordings, add the full name as another name of the speaker profile, for example "Mohammad Najjar" for the speaker "Mohammed". Only your own speaker profiles are used.
