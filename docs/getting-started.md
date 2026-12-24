# Quick Start Guide

Get Speakr up and running in a few minutes using the pre-built Docker image! This guide will walk you through the fastest way to deploy Speakr with either OpenAI Whisper API or a [custom ASR endpoint](features.md#speaker-diarization).

> **Note:** If you want to use the ASR endpoint option for speaker diarization features, you'll need to run an additional Docker container (`onerahmet/openai-whisper-asr-webservice`). See [Running ASR Service for Speaker Diarization](getting-started/installation.md#running-asr-service-for-speaker-diarization) for detailed setup instructions.

## Prerequisites

Before you begin, make sure you have Docker and Docker Compose installed on your system. You will also need a way to reach a text model and a transcription service: a cloud API key such as OpenAI or OpenRouter, a local server, or a transcription service configured in System settings after the first start. For the system requirements of a production deployment, see [Prerequisites](getting-started/installation.md#prerequisites).

## Step 1: Create Project Directory

First, create a directory for your Speakr installation and navigate into it:

```bash
mkdir speakr
cd speakr
mkdir -p uploads instance
```

The `uploads` and `instance` directories hold your recordings and database and are mounted by the Compose file. Files written by the container in these directories are owned by root, so `sudo` can be required to change or remove them on the host.

## Step 2: Download Configuration Files

Download the Docker Compose configuration and the environment reference:

```bash
# Download docker compose example
wget https://raw.githubusercontent.com/murtaza-nasir/speakr/master/config/docker-compose.example.yml -O docker-compose.yml

# Download the environment reference (supports all providers)
wget https://raw.githubusercontent.com/murtaza-nasir/speakr/master/config/env.example -O .env
```

If `wget` is not installed (for example on a stock macOS install), download the same URLs with `curl -o <file> <url>` instead.

The transcription provider is detected from these settings:

- **OpenAI**: Set `TRANSCRIPTION_MODEL=gpt-transcribe`. Use `gpt-4o-transcribe-diarize` instead if you need OpenAI to identify speakers, keeping in mind that OpenAI shuts it down on 26 February 2027.
- **Self-hosted ASR/WhisperX**: Set `ASR_BASE_URL=http://your-asr:9000`, and `ASR_API_KEY` only when the service requires a key
- **Legacy Whisper**: Set `TRANSCRIPTION_MODEL=whisper-1`

> **Note:** For self-hosted ASR with speaker diarization, you'll need an additional Docker container. See [Running ASR Service for Speaker Diarization](getting-started/installation.md#running-asr-service-for-speaker-diarization) for complete setup instructions.

## Step 3: Configure Your API Keys

Open the `.env` file in your preferred text editor. Configure a text model and a transcription service; each works with a cloud API key or with a self-hosted or local server:

### Text Generation Model (for summaries, titles, chat)

```bash
# For text generation - OpenRouter (recommended, access to many models)
TEXT_MODEL_BASE_URL=https://openrouter.ai/api/v1
TEXT_MODEL_API_KEY=your_openrouter_api_key_here
TEXT_MODEL_NAME=openai/gpt-4o-mini
```

OpenRouter provides access to multiple models including GPT-4, Claude, and others. Alternatively, you can use OpenAI directly:

```bash
# For text generation - OpenAI direct
TEXT_MODEL_BASE_URL=https://api.openai.com/v1
TEXT_MODEL_API_KEY=sk-your_openai_api_key
TEXT_MODEL_NAME=gpt-4o-mini
```

A local server such as Ollama, vLLM or llama.cpp works as well: set `TEXT_MODEL_BASE_URL` to its address (for example `http://localhost:11434/v1`) and leave out `TEXT_MODEL_API_KEY` if the server needs no key. To change how much a model reasons, or to turn reasoning off, see [Provider-Specific Request Parameters](admin-guide/model-configuration.md#provider-specific-request-parameters).

For OpenAI's latest GPT-5 models (`gpt-5`, `gpt-5-mini`, `gpt-5-nano`), you must use the OpenAI API directly. See the [Model Configuration Guide](admin-guide/model-configuration.md) for detailed GPT-5 setup.

### Transcription Service

Choose ONE of the following options. The transcription service can also be configured after the first start, in **Admin -> System settings -> Transcription models**, with no transcription variable in `.env`; see [Transcription without environment variables](admin-guide/model-configuration.md#transcription-without-environment-variables). Until a default model exists, recordings fail with the message "No default transcription model is configured".

**Option A: OpenAI Transcribe (Recommended for a quick start)**
```bash
TRANSCRIPTION_API_KEY=sk-your_openai_api_key
TRANSCRIPTION_MODEL=gpt-transcribe
```
This needs no GPU and no self-hosted service. Whether speakers are identified depends on the connector: OpenAI's `gpt-4o-transcribe-diarize` labels them, while `gpt-transcribe` does not, and self-hosted ASR endpoints and the other diarizing connectors return speaker labels of their own. For longer files (over ~23 minutes) with `gpt-4o-transcribe-diarize`, speaker tracking across chunks supports up to 4 speakers.

> **Note:** OpenAI shuts down `whisper-1`, `gpt-4o-transcribe`, `gpt-4o-mini-transcribe` and `gpt-4o-transcribe-diarize` on 26 February 2027. `gpt-transcribe` replaces them but does not identify speakers. For speaker labels, use a [self-hosted ASR endpoint](getting-started/installation.md#for-self-hosted-asr-endpoint-recommended-for-best-quality) or another connector that diarizes.

**Option B: Self-hosted ASR/WhisperX (Best for privacy)**
```bash
ASR_BASE_URL=http://whisper-asr:9000
# ASR_API_KEY=the_key_of_the_service  # only when the service requires a key
ASR_DIARIZE=true
# Optional: Enable voice profiles (WhisperX, or OpenASR from openasr#379 onward)
ASR_RETURN_SPEAKER_EMBEDDINGS=true
```
Requires running an additional ASR container. See [Running ASR Service for Speaker Diarization](getting-started/installation.md#running-asr-service-for-speaker-diarization) for setup instructions.

**Option C: Legacy Whisper (No diarization)**
```bash
TRANSCRIPTION_API_KEY=sk-your_openai_api_key
TRANSCRIPTION_MODEL=whisper-1
```

Speaker [diarization](features.md#speaker-diarization) is enabled automatically by the connectors that support it, such as a self-hosted ASR endpoint or OpenAI's `gpt-4o-transcribe-diarize`, and lets Speakr label different speakers in your recordings. After transcription, you'll need to [identify speakers](user-guide/transcripts.md#speaker-identification) to build your speaker library.

## Step 4: Configure Admin Account

Speakr automatically creates an admin user on first startup. Configure these credentials in your `.env` file before launching:

```bash
ADMIN_USERNAME=admin
ADMIN_EMAIL=admin@example.com
ADMIN_PASSWORD=your-own-password
```

The example file leaves `ADMIN_PASSWORD` empty: set a password of your own, 8 characters or more. No admin account is created while it is empty, and with registration closed nobody can sign in. This admin account will be created automatically when you first start Speakr, and you'll use these credentials to sign in. The first user created through this method becomes the system administrator with full access to all features including user management and system settings.

## Step 5: Launch Speakr

With your configuration complete, start Speakr using Docker Compose:

```bash
docker compose up -d
```

The first launch will take a few minutes as Docker downloads the pre-built image (about 4.4GB for the full image, or about 725MB for the `lite` tag) and initializes the database. You can monitor the startup process by viewing the logs:

```bash
docker compose logs -f app
```

Look for a Gunicorn message indicating that the server is listening on port 8899. Press Ctrl+C to exit the log view (this won't stop the container).

## Step 6: Access Speakr

Once the container is running, open your web browser and navigate to:

```
http://localhost:8899
```

Sign in with the email address and password from Step 4 (`ADMIN_EMAIL` and `ADMIN_PASSWORD`). The sign-in form asks for an email address, not the `ADMIN_USERNAME`. You should now see the Speakr main screen, ready for your first recording.

## Your First Recording

After signing in, you can immediately start using Speakr. Click the "New recording" button in the top navigation to either upload an existing audio file or start a [live recording](user-guide/recording.md). For detailed instructions, see the [recording guide](user-guide/recording.md). For uploads, Speakr supports [common audio formats](faq.md#what-audio-formats-does-speakr-support) like MP3, M4A, WAV, and more, with files up to 250MB by default. You can adjust this limit in [system settings](admin-guide/system-settings.md). For live recording, you can capture from your microphone, system audio, or both simultaneously.

## Setting Up Collaboration (Optional)

If you're using Speakr with your family or team, you can leverage powerful collaboration features including groups, group tags, and automatic sharing. These features work great for project teams, departments, or families who want to automatically share certain types of recordings.

### Creating a Group

As an admin, you can create groups to organize users who regularly collaborate:

1. Navigate to **Admin → User Groups** in the admin dashboard
2. Click "Create group" and enter a group name (e.g., "Engineering Team", "Family", "Sales Department")
3. Optionally assign a group admin who can manage group settings
4. Add members by searching for usernames and clicking to add them
5. Save the group

### Creating Group Tags

Group tags automatically share recordings with all group members when applied:

1. While editing or creating a group, navigate to the **Tags** section
2. Click "Create Group Tag" and enter:
    - **Tag name**: What the tag will be called (e.g., "Team Meetings", "Family Events")
    - **Color**: Choose a color for easy visual identification
    - **Custom prompt** (optional): AI instructions for how to summarize recordings with this tag
    - **Protected**: Enable to prevent automatic deletion by retention policies
    - **Retention days** (optional): Auto-delete recordings after this many days (leave blank to keep forever)
3. Save the tag

When any group member applies this tag to a recording, all group members automatically get access to it.

### Sharing a Recording with a Group

There are two ways to share recordings with groups:

**Method 1: Using Group Tags** (Automatic)

1. When uploading or after creating a recording, click the tag icon
2. Select any group tag you have access to
3. All group members automatically receive access to this recording
4. Future group members will NOT see historical recordings, only new ones tagged after they join

**Method 2: Individual Sharing** (Manual)

1. Open any recording and click the share icon (users icon) in the toolbar
2. Search for and select users to share with
3. Choose permission level: view-only, edit, or reshare
4. Each user receives immediate access

For more details on collaboration features, see the [Sharing & Collaboration guide](user-guide/sharing.md).

## Optional Features

### Enable Ask Ambrose

[Ask Ambrose](user-guide/inquire-mode.md) allows you to search across all your recordings using natural language questions. Learn more about [semantic search capabilities](features.md#semantic-search-ask-ambrose) in the features guide. To enable it, set this in your `.env` file:

```bash
ENABLE_INQUIRE_MODE=true
```

Then restart the container with `docker compose restart` for the change to take effect.

Once Ask Ambrose works, you can additionally try the [agentic mode beta](user-guide/inquire-mode.md#agent-mode-beta) (`ENABLE_INQUIRE_AGENT=true`), which answers by iteratively searching and reading your recordings, with live activity display and timestamped, click-to-play citations. The agent also gives the recording chat access to your library. See [Ambrose settings](admin-guide/ambrose.md).

### Enable User Registration

By default, only the admin can create new users. Learn more about [user management](admin-guide/user-management.md) in the admin guide. To allow self-registration, set:

```bash
ALLOW_REGISTRATION=true
```

To restrict registration to specific email domains (e.g., for company use), set:

```bash
REGISTRATION_ALLOWED_DOMAINS=company.com,subsidiary.org
```

Leave empty to allow all domains.

To require administrator approval for new accounts, set:

```bash
REGISTRATION_REQUIRES_APPROVAL=true
```

`ALLOW_REGISTRATION=false` closes local registration either way. With `ALLOW_REGISTRATION=true` and approval off (the default), a new account can sign in at once. With both values `true`, a registration creates the account but the person cannot sign in until an administrator approves it in **Admin > Users**. Accounts created by an administrator are approved at once. See [Approving New Accounts](admin-guide/user-management.md#approving-new-accounts).

### Enable Email Verification & Password Reset

Speakr supports email verification for new registrations and password reset functionality. This works with both open registration and domain-restricted registration. Configure SMTP settings to enable:

```bash
# Enable email features
ENABLE_EMAIL_VERIFICATION=true
REQUIRE_EMAIL_VERIFICATION=true  # Block login until email is verified

# SMTP Configuration
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=your-email@gmail.com
SMTP_PASSWORD=your-app-password  # Use App Password for Gmail
SMTP_USE_TLS=true
SMTP_FROM_ADDRESS=noreply@yourdomain.com
SMTP_FROM_NAME=Speakr
```

When enabled, new users receive a verification email after registration. Password reset is available from the sign-in page via the "Forgot password?" link. See the [Email Setup Guide](admin-guide/email-setup.md) for detailed configuration including provider-specific examples for Gmail, SendGrid, Mailgun, and more.

## Stopping and Starting Speakr

To stop Speakr while preserving all your data:

```bash
docker compose down
```

To start it again:

```bash
docker compose up -d
```

Your recordings, transcriptions, and settings are preserved in the `./uploads` and `./instance` directories on your host system.

## Troubleshooting

If Speakr doesn't start properly, check the logs for error messages using `docker compose logs app`. For more detailed help, see the [Troubleshooting Guide](troubleshooting.md), particularly the [installation issues](troubleshooting.md#installation-and-setup-issues) section. Common issues include incorrect API keys, which will show authentication errors in the logs, or port conflicts if another service is using port 8899. You can change the port by editing the `docker-compose.yml` file and modifying the ports section.

If transcription fails, verify your API keys are correct and you have sufficient credits with your chosen service. The logs will show detailed error messages that can help identify the issue.

---

Next: [Installation Guide](getting-started/installation.md) for production deployments and advanced configuration