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

The bot leaves when you select **Leave meeting**, when the meeting ends, or after the time limit your administrator set (three hours by default). When everyone leaves without ending the meeting for all, the bot stays in the open call until about 10 minutes of silence have passed; your administrator can change this time. To get the recording sooner, end the meeting for everyone or select **Leave meeting**. The meeting then moves from **Meetings** to **Recently finished** in the processing queue, and a message says when the recording is in your library.

The recording has the title you entered, or "<Platform> meeting <date and time>" until a title is generated from the transcript. The meeting date, the tags, the folder and your notes are set. The transcript and the summary follow as with an upload; while the transcript is made, the Transcript tab shows the progress.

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

## From your Outlook calendar

When your administrator has set it up, **Account settings → Calendar** connects your Outlook calendar. The bot is then sent to your meetings shortly before they start, and the recordings are added to your account as if you had sent the bot by hand.

1. Click **Connect Outlook calendar** and sign in with your Microsoft account. Speakr asks only to read your calendar (and to keep that access, so you need not sign in again). It never changes your calendar.
2. Choose **Which meetings get the bot**:
    - **None**: only the meetings you switch on in the list below.
    - **All online meetings I accepted or organize**: every such meeting with a Teams, Zoom, Google Meet or Webex link. A tentative answer counts as accepted.
    - **Only meetings I organize**.
    - **Only meetings organized by someone of my organization**: the organizer's address is in your organization's domain. The invitation need not be accepted; a declined one gets no bot.
    - **Only meetings with a keyword**: the subject or the text holds the keyword, `#speakr` unless you set another, and you accepted or organize the meeting.
3. **Coming meetings** lists the next hours of your calendar with the organizer and the attendees of each meeting, and says whether the bot joins. In a large meeting, **+N more** shows all attendees. Set **Send the bot** or **No bot** for a single meeting to override your choice above.

The meeting link is taken from the Teams or other online meeting of the event, else from its location or text. A meeting without a link of a supported platform gets no bot. A meeting that is moved gets its bot at the new time; a cancelled or declined meeting gets none. Your calendar sends one bot to a meeting; a colleague who also connected a calendar sends one of their own to the same meeting.

The usual rules apply: one bot of yours at a time, the bots of the server, your storage and your transcription budget. When the bot of the previous meeting is still in its meeting, Speakr tries again every minute until 15 minutes after the start.

When the bot of a recurring meeting is **not admitted** three times in a row, Speakr stops sending it to that series and the list shows the series as paused. **Resume series**, or **Send the bot** on one of its meetings, starts it again.

**Disconnect** removes the connection and everything Speakr stored about your calendar. To also withdraw Speakr's access on the Microsoft side, remove the app under *My Apps* (`myapps.microsoft.com`) or ask your administrator.

As with a bot sent by hand, tell the other participants that the meeting is recorded.

## On a phone

The same steps work on a phone: **New recording** opens the choice of upload, recording and **Record a meeting**. The meeting view takes the whole screen; **Back** returns to the list.
