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

![The recording chat: a question about offline mode, an answer with numbered citations, the Sources list with times and speakers, and the line "Chats are kept until you close this tab." under the chat box](../assets/images/screenshots/ambrose-recording-chat.png)

Ambrose answers from the full transcript of the recording, its participants and your notes on it. Earlier questions in the chat are kept in mind, so you can ask follow-up questions such as "What solutions were proposed?" after a question about the budget.

For tips on questions and for the export buttons, see [Ask Ambrose about a recording](transcripts.md#ask-ambrose-about-a-recording).

### Chats per recording

Each recording has its own chat. When you open another recording, its own chat is shown, and the chat of the first recording is still there when you come back.

- Chats are kept in the browser tab. They survive a page reload and are removed when you close the tab. The line "Chats are kept until you close this tab." under the chat box is a reminder.
- Up to 20 recordings keep a chat. When a 21st recording gets one, the least recently used idle chat is removed; the chat on screen and a chat that is still answering are never removed.
- A small chat icon on a recording's row in the sidebar marks a recording with a chat in this tab. Empty chats and incognito recordings have no icon.
- You can open another recording while an answer is still arriving. The answer goes on in the chat of its own recording, and the chat icon on that recording's row pulses while Ambrose is answering.
- When the answer is ready, a short message with the name of the recording appears, such as "Ambrose answered in Weekly sync". Click the message to open that recording. If Ambrose could not answer, the message reads "Ambrose couldn't answer in" and the name.

![The recording list in the sidebar, with the chat icon on the rows of two recordings that have a chat in this tab](../assets/images/screenshots/ambrose-chat-mark.png)

Download the chat or save it as a note before you close the tab if you want to keep it.

### Saving a chat as a note

You can save an Ambrose answer or the whole chat to the Notes of the recording, where it stays after you close the tab. Use the **Save chat as note** icon in the header of the floating chat or in the phone chat action row to save the chat. Under a finished answer, next to **Copy** and the Word download button, **Save this answer as note** saves that answer with the question before it. These buttons appear only when there is at least one finished answer that did not fail, and never on an incognito recording.

The note is saved to your own private notes on the recording. On a recording you own, it is saved to the owner notes in the Notes tab. On a recording shared with you through an Internal share, including one you can only view, it is saved to your personal notes on that recording. Only you can see these notes. Saving from a shared recording never changes the owner's notes or anyone else's notes.

In the dialog, **What to save** offers **Whole chat** and **Selected answer and its question**. The header button starts with **Whole chat**, and the button under an answer starts with that answer and its question; you can switch between them before saving. Under **Add to your notes**, choose **Append to the end**, **Add to the beginning** or **Replace all current notes**. Append is selected every time the dialog opens. If your notes are empty, all three choices save just the exported text. A preview shows the exact Markdown result before you save.

**Replace all current notes** asks for confirmation before saving. For owner notes, the replaced text can be restored from [version history](transcripts.md#version-history) when version history is on for your recordings and the replaced text has not yet been removed under its retention settings. For personal notes on a shared recording there is no version history, so a replacement cannot be undone. When version history is off or the replaced owner notes are no longer kept, replacing them cannot be undone either.

The export is written as Markdown. A heading with the assistant name and the local date and time, the escaped recording title and the scope open the note. Each exchange shows the question as a blockquote with Markdown characters escaped, then the answer as written. Citations keep the numbers shown in the chat, and each **Sources** list gives the cited passages with their time, speaker and quote, marked as verified or with "Quote not found in the transcript". A citation of another recording becomes a link such as `/recordings/73?t=125`. The heading, labels and date follow your interface language. A trailing Sources section written by the model is removed only when it contains nothing but citations.

Model reasoning, the steps and activity summary of an answer, the keyword-search notice, failed answers, stopped answers with no text and an answer that is still being written are left out. The dialog lists them as warnings. An answer you stopped, one cut off at the output limit and one ended by a lost connection are saved as far as they got, with a notice in a blockquote that the answer is incomplete. A warning that an earlier version of Speakr added to the answer text is moved to that notice when it can be recognized. An answer stopped in an earlier version has no marker and is saved as ordinary complete text.

When the dialog opens, it keeps a copy of the chat at that moment and uses the local time for the heading. It loads the latest notes of the recording from the server. Nothing is saved until you press **Save to notes**, or **Replace notes** in Replace mode; there is no autosave. If the Notes editor of the recording is open, Speakr asks first: choose **Save notes and continue** to save the open notes and go on to the export, or **Keep editing** to stop. If the notes changed on the server while the dialog was open, Speakr loads the latest notes, updates the preview in the same mode and scope, and asks you to press Save again. The save writes only the notes and does not trigger an automatic file export or refresh automatically exported files.

The resulting note can have at most 200,000 characters. The dialog counts the whole result and never cuts it shorter. When it is too long, Save is disabled with the count and the reason, and you can choose Replace, cancel or shorten your notes. When loading or saving fails because you are offline, the recording is no longer available or your access ended, or the server reports an error, the dialog shows the error and lets you retry where possible, or close it. A save whose reply was lost is safe to retry. When the save succeeds, a short message offers **Open Notes** to open the recording on its Notes tab.

Saving a note does not keep the chat itself. The chat still lasts only in the browser tab and is removed when you close the tab; only the saved note remains, as normal notes on the recording. A note saved from a chat follows the same rules as any other change to owner notes, including version history, and personal notes on shared recordings are never versioned.

### Incognito recordings

An incognito recording has a chat as well, with these differences:

- The chat is never stored. It is removed when you open another recording or close the tab.
- Ambrose answers from the transcript of the incognito recording only. It does not search your other recordings.
- An answer can be copied but not downloaded or saved as a note: no download or note buttons are shown for an incognito recording, and the note action is refused if it is triggered directly.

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
