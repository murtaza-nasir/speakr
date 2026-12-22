# Recording meetings with a bot

A meeting bot joins a Teams, Zoom, Google Meet or Webex meeting under a name such as "Speakr recorder", records the audio and leaves. You can take notes while it records. After the meeting, the audio is stored as a new recording in your library and is transcribed and summarized like an upload.

Your administrator sets up the meeting-bot service and turns the feature on for each account (see [Meeting bots](../admin-guide/meeting-bots.md)). Without it, the **Record a meeting** tab is not shown.

!!! note "Recording laws"
    Recording laws and the policies of the meeting apply. In many places, every participant must agree to the recording. The bot's name always says that it records, and on most platforms the bot can post a notice in the meeting chat.

## Sending a bot to a meeting

1. Open **New recording** and choose **Record a meeting**.
2. Paste the link to the meeting under **Meeting link**. The platform is recognized from the link; links of Teams, Zoom, Google Meet and Webex are accepted.
3. Check the **Bot name**. This is the name people see in the meeting. It must include a word such as "recorder", "recording" or "notetaker". Teams accepts only letters, digits, spaces and `- ' . _ @` in a name.
4. Leave **Post a notice in the meeting chat** on to have the bot write "Speakr is recording this meeting for <your name>." when it joins, where the platform allows it.
5. Optionally, enter a **Title** and choose tags and a folder for the recording.
6. Select **Start**.

The meeting view opens, and the bot joins the meeting.

## Admitting the bot

Most meetings hold a guest in the lobby or waiting room. While the bot waits, the meeting view shows **Waiting to be admitted** and the bot's name. Someone in the meeting admits it in the same way as any other guest. The recording starts when the bot is in the meeting.

The meeting view can show **Waiting to be admitted** for up to about 30 seconds after the bot was admitted. The bot is already recording during that time, and the full audio is in the recording.

## The meeting view

The meeting view follows the bot while it works:

- **State.** Joining, Waiting to be admitted, Recording, Leaving, Processing and Done, each with a short explanation.
- **Recording.** A red dot and the time since the recording started.
- **Notes.** A notes field in Markdown. The notes are saved while you type and become the notes of the recording. They can be changed until the recording is stored; after that, they are edited in the recording.
- **Back.** Returns to your library. The bot keeps recording.
- **Leave meeting.** Makes the bot leave after a confirmation. The audio recorded so far is kept.
- **Open recording.** Opens the new recording when it is ready.

To return to the meeting view, open the processing queue and select the meeting under **Meetings**.

## After the meeting

The bot leaves when you select **Leave meeting**, when the meeting ends, or after the time limit your administrator set (three hours by default). The meeting then moves from **Meetings** to **Recently finished** in the processing queue, and a message says when the recording is in your library.

The recording has the title you entered, or "<Platform> meeting <date and time>" until a title is generated from the transcript. The meeting date, the tags, the folder and your notes are set. The transcript and the summary follow as with an upload; while the transcript is made, the Transcript tab shows the progress.

### Who was speaking

When the meeting-bot service reports it, the recording keeps the names of the participants and when the platform highlighted each of them as speaking. Speakr compares these times with the voices of the transcript, and the [speaker identification dialog](transcripts.md#speaker-identification) shows the result below a speaker without a name:

- **Shown speaking in the meeting: Alice Example (92%).** While this voice spoke, Alice Example was highlighted for 92% of the time. **Use** enters the name.
- **Several voices came through the connection of Meeting Room 2.** A participant is a connection, not a person: several people can sit at one microphone. You decide who is who.
- **Alice Example and Bob Sample were both shown speaking.** The transcript may have put two people under one speaker. Check the segments, and assign them to two speakers when needed.

These are hints. No speaker is named from them alone. With automatic speaker labelling, a hint can settle which of two similar saved voices is speaking, or support a voice match just below the threshold; a clear match with another saved voice counts more than the hint. **Identify from conversation** gives the hints to the text model together with the transcript, to be checked against what is said.

## When a bot cannot record

A failed bot is listed under **Failed** in the processing queue, with the reason:

| Reason | Meaning |
|---|---|
| Not admitted to the meeting | Nobody admitted the bot from the lobby in time. |
| Removed from the meeting | Someone in the meeting removed the bot. |
| The link is not valid | The meeting does not exist or the link is incomplete. |
| Blocked by the meeting's policy | The organiser's account does not allow guests or bots. |
| Could not join the meeting | The platform refused the bot before the lobby. Google Meet often refuses bots in this way. |
| Error of the meeting bot service | The service failed. Your administrator can check it. |

The form can also refuse to send a bot, for example when you already have a bot in a meeting, when all bots of the server are in use, or when your storage or monthly transcription budget is used up. The message names the reason.

## Your defaults

In **Account settings → Preferences → Meeting bot**, set the **Default bot name** the form starts with and whether **Post a notice in the meeting chat** is on by default. An empty name means the name your administrator set.

## On a phone

The same steps work on a phone: **New recording** opens the choice of upload, recording and **Record a meeting**. The meeting view takes the whole screen; **Back** returns to the list.
