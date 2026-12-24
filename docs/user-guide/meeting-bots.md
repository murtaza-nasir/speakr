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

### When a bot is already in the meeting

One bot is sent to a meeting, also when several people in the meeting use Speakr. If another person has already sent a bot, the message "A bot is already in this meeting" is shown after you select **Start**. The name of the sender is not shown. What happens next depends on your calendar:

- **Join the request** is offered when you and the person who sent the bot have both connected your Outlook calendars, and both of you accepted the same invitation. You then also receive the recording.
- **Ask for the recording** is offered otherwise. The person who sent the bot sees your name and accepts or declines. Until then, **Waiting for an answer** is shown in the processing queue, and you receive no information about the recording. To take the request back, select **Withdraw**. If your request is declined, you cannot ask again for this bot.
- **Send a separate bot** is offered while you wait for the answer, and after your request was declined. You then receive a recording of your own. The host must admit this bot as well. On some servers, only one bot is allowed in a meeting, and a message is then shown.

The name of the bot in the meeting does not change, and your title, tags and notes stay your own.

### When somebody asks for your recording

If you sent the bot, the message "<name> asks for the recording" is shown under **Requests for recordings** in the processing queue, in the meeting view and in your notifications. Select **Accept** to give this person the recording, or **Decline**. You can also answer after the meeting, for seven days. When the recording exists, its owner answers. The meeting view also lists everybody else who receives the recording.

After the meeting, the organizer of the meeting is the owner of the recording if the organizer has joined the request and has connected a calendar. Otherwise the owner is the first person who asked. The recording is shared with everybody else who joined or was accepted:

- You can edit the shared recording. The owner can change or end the share, as for any other share.
- The title, the folder and the group tags are those of the owner.
- Your notes become your personal notes on the recording, and your personal tags are added for you alone.
- The recording is listed when its transcript is ready. Before that, it can be opened from the processing queue.

Depending on the settings of your server, you receive a separate recording of your own instead, with your title, folder, tags and notes.

## Admitting the bot

Most meetings hold a guest in the lobby or waiting room. While the bot waits, the meeting view shows **Waiting to be admitted** and the bot's name. Someone in the meeting admits it in the same way as any other guest. The recording starts when the bot is in the meeting.

The meeting view can show **Waiting to be admitted** for up to about 30 seconds after the bot was admitted. The bot is already recording during that time, and the full audio is in the recording.

## The meeting view

The meeting view follows the bot while it works:

- **State.** Joining, Waiting to be admitted, Recording, Leaving, Processing and Done, each with a short explanation.
- **Recording.** A red dot and the time since the recording started.
- **Notes.** A notes field in Markdown. The notes are saved while you type and become the notes of the recording. They can be changed until the recording is stored; after that, they are edited in the recording.
- **Back.** Returns to your library. The bot keeps recording.
- **Leave meeting.** Makes the bot leave after a confirmation. The audio recorded so far is kept. If other people also asked for the bot, only your own request ends: the bot stays until all of them have left, and you still receive the recording.
- **Open recording.** Opens the new recording when it is ready.

To return to the meeting view, open the processing queue and select the meeting under **Meetings**.

## After the meeting

The bot leaves when everybody who asked has selected **Leave meeting**, when the meeting ends, or after the time limit your administrator set (three hours by default). When everyone leaves without ending the meeting for all, the call is still open. The bot then usually leaves after about 10 minutes of silence, or after a different time set by your administrator. In a Teams call, the bot can stay until the time limit. To get the recording sooner, end the meeting for everyone or select **Leave meeting**. The meeting then moves from **Meetings** to **Recently finished** in the processing queue, and a message is shown when the recording is in your library.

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

The form can also refuse to send a bot, for example when you already have a bot in another meeting, when the bot is just leaving this meeting, when all bots of the server are in use, or when your storage or monthly transcription budget is used up. The message names the reason.

## Your defaults

In **Account settings → Preferences → Meeting bot**, set the **Default bot name** the form starts with and whether **Post a notice in the meeting chat** is on by default. An empty name means the name your administrator set.

## Bots from an Outlook calendar

When the calendar connection has been set up by your administrator, you can connect your Outlook calendar in **Account settings → Calendar**. A bot is then sent to the chosen meetings shortly before the start, and the recordings are added to your account as for a bot sent by hand.

1. Click **Connect Outlook calendar** and sign in with your Microsoft account. The requested permissions are to read your calendar and to keep this access between sign-ins. Your calendar is not changed.
2. Choose **Which meetings get the bot**:
    - **None**: bots are sent only to meetings that you switch on in the list of coming meetings.
    - **All online meetings I accepted or organize**: all accepted or organized meetings with a Teams, Zoom, Google Meet or Webex link. A tentative answer counts as accepted.
    - **Only meetings I organize**.
    - **Only meetings organized by someone of my organization**: the organizer's address is in your organization's domain, and you accepted or organize the meeting. A tentative answer counts as accepted.
    - **Only meetings with a keyword**: the keyword is in the subject or the text, and you accepted or organize the meeting. The default keyword is `#speakr`.
3. Check the list under **Coming meetings**. The list shows the meetings of the next hours, with the organizer, the attendees and whether a bot will be sent. For a large meeting, click **+N more** to see all attendees. To make an exception for a single meeting, select **Send the bot** or **No bot**.

The meeting link is taken from the online meeting of the event, or else from the location or the text. Bots are not sent to meetings without a link to a supported platform, or to cancelled or declined meetings. For a moved meeting, the bot is sent at the new time. When a colleague has also chosen the bot for the same meeting, one bot is sent. Both of you receive the recording when the same invitation is in both calendars. Otherwise the second person asks for the recording, and the list shows **Waiting for an answer** (see [When a bot is already in the meeting](#when-a-bot-is-already-in-the-meeting)).

The limits are the same as for a bot sent by hand: the number of bots at the same time for one user and for the server, your storage and your transcription budget. When your previous meeting is still being recorded, another attempt is made every minute until 15 minutes after the start.

When the bot is **not admitted** to a recurring meeting three times in a row, the series is paused and marked as paused in the list. To send bots again, select **Resume series**, or **Send the bot** for one of the meetings.

To remove the connection and all stored calendar data, select **Disconnect**. The connection is also removed when your administrator withdraws your permission to record meetings. To also withdraw the access in your Microsoft account, remove the app under *My Apps* (`myapps.microsoft.com`) or ask your administrator.

Please tell the other participants that the meeting is recorded.

## On a phone

The same steps work on a phone: **New recording** opens the choice of upload, recording and **Record a meeting**. The meeting view takes the whole screen; **Back** returns to the list.
