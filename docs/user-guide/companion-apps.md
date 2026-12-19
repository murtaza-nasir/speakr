# Unofficial Companion Apps

The apps on this page were built by members of the community. They are used with your own Speakr server through the [REST API](api-reference.md), usually with an [API token](api-tokens.md). They are maintained by their authors, not by the Speakr project, and we have not tested them ourselves. Please report problems with an app to its own repository.

## Minutes for Speakr

**Platforms:** Android, Windows. **Source:** [github.com/Inrego/SpeakrApp](https://github.com/Inrego/SpeakrApp) (MIT).

A companion app for recording on the device and uploading the recordings to your Speakr server, with automatic recording and automatic uploads from a folder.

## MeetingRecorder

**Platform:** Windows 10 and 11. **Source:** [github.com/Feridoun/MeetingRecorder](https://github.com/Feridoun/MeetingRecorder) (MIT).

A tray app for recording both sides of a Teams, Zoom, Meet or WhatsApp call, the microphone together with the other participants, without a virtual audio cable. A recording is started and stopped with a hotkey and uploaded to Speakr with an API token, with Speakr tags chosen from the tray menu. Uploads are retried when the server cannot be reached. It is installed from the project's releases page or with `winget install Feridoun.MeetingRecorder`.

## Mimio

**Platform:** Windows (x64). **Source:** [github.com/i-iooi-i/Mimio](https://github.com/i-iooi-i/Mimio) (MIT).

A desktop client based on Minutes for Speakr, with a compact floating recorder, recording search, a transcript and summary workspace, and an English and Simplified Chinese interface. Automatic summarization and the transcription and summary settings of a folder can be changed from the app.

## speakr-mcp

**Type:** MCP server for AI assistants. **Source:** [github.com/jjsmackay/speakr-mcp](https://github.com/jjsmackay/speakr-mcp) (MIT).

A Model Context Protocol (MCP) server for assistants such as Claude Code and Claude Desktop. With it, an assistant can search your recordings, read their summaries, notes and transcripts, and ask questions across them with Inquire. The server is used with an [API token](api-tokens.md) and is read-only unless its write tools are turned on. Speakr v0.11 or later is required. Transcripts and Inquire answers are text from recordings, so an assistant that also has other tools should treat them as untrusted input.

## Adding an app

To suggest an app for this page, please open a discussion with a link to its source code.
