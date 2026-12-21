# Frequently Asked Questions

These are the questions that come up most often when people start using Speakr. The answers here will save you time and help you understand how to get the most from the platform.

## General Questions

### What is Speakr exactly?

Speakr is a self-hosted web application that transforms your audio recordings into organized, searchable, and intelligent notes. It combines [transcription](features.md#core-transcription-features), [AI summarization](features.md#automatic-summarization), [speaker identification](features.md#speaker-diarization), and [semantic search](user-guide/inquire-mode.md) into a single platform you control completely. If you self-host an ASR model like a Whisper endpoint or the recommended ASR service, and an openAI compatible API for LLMs, your data never leaves your infrastructure, giving you complete privacy and control.

### How is Speakr different from other transcription services?

The key difference is self-hosting - you run Speakr on your own server, keeping complete control of your data. Beyond privacy, Speakr integrates transcription with AI-powered features like [intelligent summarization](features.md#automatic-summarization), [interactive chat](user-guide/transcripts.md) with your recordings, and [semantic search](user-guide/inquire-mode.md) across all your content. It's not just about converting speech to text; it's about making that text useful and accessible.

### What audio formats does Speakr support?

Speakr handles most common audio formats including MP3, WAV, M4A, OGG, FLAC, and more. The system uses FFmpeg internally to process audio, so essentially any format FFmpeg supports will work. Video files containing audio tracks are also supported - Speakr will extract and process the audio component.

### Can multiple people use the same Speakr instance?

Yes, Speakr is designed as a multi-user system. Each user has their own account with separate recordings, settings, and speaker libraries. Admins can [create and manage user accounts](admin-guide/user-management.md). See [system statistics](admin-guide/statistics.md) to monitor usage, monitor usage, and configure system-wide settings. Users can't see each other's recordings unless explicitly shared through [share links](user-guide/sharing.md). Learn about [sharing security](user-guide/sharing.md#security-and-privacy-considerations).

## Installation and Setup

### What are the minimum system requirements?

Speakr runs comfortably on modest hardware. You need at least 2GB of RAM, though 4GB is recommended for better performance. CPU requirements depend on your usage - a dual-core processor handles single-user instances fine, while busy multi-user installations benefit from more cores. Storage needs depend on your recording volume, but start with at least 20GB free space for the application and initial recordings.

### Do I need to know Docker to install Speakr?

Basic Docker knowledge helps but isn't essential. The [quick start guide](getting-started.md) provides exact commands to copy and run. For production deployments, see the [installation guide](getting-started/installation.md). You'll need to install Docker and Docker Compose on your server, create a configuration file with your API keys, then run a single command to start everything. The hardest part is usually getting your API keys from OpenAI or OpenRouter.

### Can I run Speakr on a Raspberry Pi?

Yes, Speakr can run on a Raspberry Pi 4 or newer with at least 4GB of RAM. Performance won't match a full server, especially for transcription processing, but it's perfectly usable for personal use. The ARM-compatible Docker images work out of the box. Just be patient with longer processing times for large recordings.

### Can I use the ASR webservice for speaker diarization on Mac?

The optional ASR webservice (`onerahmet/openai-whisper-asr-webservice`) that provides [speaker diarization](features.md#speaker-diarization) has specific requirements on macOS:

**GPU limitation**: GPU passthrough doesn't work on macOS because Docker runs containers within a Linux VM. This is a fundamental Docker limitation on Mac.

**Solution**: Use the standard CPU image instead of the GPU version:

- Use `onerahmet/openai-whisper-asr-webservice:latest` (NOT `:latest-gpu`)
- The `:latest` tag provides both amd64 (Intel) and arm64 (Apple Silicon) architectures
- Processing will be slower without GPU acceleration but fully functional

Example configuration for Mac:
```bash
docker run -d -p 9000:9000 \
  -e ASR_MODEL=base \
  -e ASR_ENGINE=whisperx \
  -e HF_TOKEN=your_huggingface_token \
  onerahmet/openai-whisper-asr-webservice:latest
```

Note: If you don't need speaker identification in your transcriptions, you can use Speakr with the standard Whisper API instead, which doesn't require this additional container.

### Can Speakr run offline?

Yes, Speakr can run completely offline once set up. The Docker image contains all dependencies. For offline use:

- Use a local ASR endpoint (like the WhisperX container) for transcription
- Use Ollama or another local LLM for summaries
- **Ask Ambrose**: The embedding model downloads automatically on first use and caches to `instance/huggingface/`. After the initial download, it loads from cache without needing internet access. This applies to the full image; the `lite` image contains no embedding model and uses text search for Ask Ambrose unless `EMBEDDING_BASE_URL` points at an embedding provider.

Run Speakr once with internet access to cache the embedding model, then disconnect - everything works offline.

### How do I backup my Speakr data?

Your Speakr data consists of three essential components: the SQLite database in the `instance/` directory, audio files in the `uploads/` directory (when using local storage), and your configuration in the `.env` file. To create a complete backup, stop the container first so the database is consistent, then back up all three:

```bash
docker compose down
tar czf speakr_backup_$(date +%Y%m%d).tar.gz uploads/ instance/ .env
docker compose up -d
```

Do not copy `instance/transcriptions.db` on its own while Speakr is running. The database runs in WAL mode, so a single-file copy of a live database can miss the changes in `transcriptions.db-wal` and restore an inconsistent or older state. For a backup without downtime, use SQLite's online backup API as shown in [Backup Strategy](getting-started/installation.md#backup-strategy), and test a restore into a scratch directory before relying on it.

If you use S3 storage for audio files (`FILE_STORAGE_BACKEND=s3`), the audio lives in the bucket. Provider durability is not a backup: it does not protect against deletion, a mistaken lifecycle rule, ransomware or an application-level mistake. Enable versioning and object retention, or copy the bucket to independent storage, and still back up `instance/` and `.env`. Regular automated backups are highly recommended for production use.

## Transcription and AI Features

### How accurate is the transcription?

Transcription accuracy depends on several factors - audio quality, speaker clarity, background noise, and technical vocabulary. See the [troubleshooting guide](troubleshooting.md#poor-transcription-quality) for tips. Configure [custom prompts](admin-guide/prompts.md) for technical vocabulary. With good audio, expect 90-95% accuracy for clear English speech. Accuracy decreases with heavy accents, multiple overlapping speakers, or poor recording quality. The ASR endpoint with speaker diarization often provides better practical usability even if raw accuracy is similar.

### What's the difference between Whisper API and ASR endpoints?

Whisper API provides basic transcription - converting speech to text without speaker identification. The [basic ASR container](getting-started.md#transcription-service) (`onerahmet/openai-whisper-asr-webservice`) offers advanced features like [speaker diarization](features.md#speaker-diarization), which identifies and labels different speakers in the conversation. For a self-hosted setup, the installation guide recommends the WhisperX ASR Service instead; see [Running ASR Service for Speaker Diarization](getting-started/installation.md#running-asr-service-for-speaker-diarization). Learn to [manage speakers](user-guide/transcripts.md#speaker-identification) after transcription. Diarization is essential for meetings with multiple participants, while Whisper API works fine for single-speaker recordings like dictations or podcasts.

OpenAI's `gpt-4o-transcribe-diarize` model also offers cloud-based diarization. For longer files (over ~23 minutes), speaker tracking supports up to 4 speakers - recordings with more speakers may have inconsistent labels across sections.

Mistral's Voxtral model is another cloud option with built-in diarization and language detection. If you prefer self-hosted, VibeVoice ASR runs on your own GPU(s) via vLLM and provides diarization with timestamps for 50+ languages.

**Note on ASR engines**: For speaker diarization to work properly with the ASR webservice, you must use `ASR_ENGINE=whisperx`, not `faster_whisper`. While faster_whisper provides transcription, it doesn't support speaker identification.

### Can Speakr transcribe languages other than English?

Yes, Speakr supports multiple languages through its transcription services. Whisper models handle dozens of languages with varying accuracy - major languages like Spanish, French, German, and Chinese work well, while less common languages may have reduced accuracy. Set your preferred language in [account settings](user-guide/settings.md#language-preferences) or leave it blank for automatic detection. See [language support details](features.md#language-support).

**Important for Chinese transcription**: When using ASR endpoints for Chinese audio, avoid using distil models (e.g., distil-large-v3) as they may incorrectly recognize Chinese as English. Use the full large-v3 model or similar non-distilled models for accurate Chinese transcription.

### How long can my recordings be?

There's no hard limit on recording length, but practical considerations apply. Very long recordings (over 2-3 hours) take longer to process, use more API credits, and can make the interface sluggish. The file upload limit defaults to 250MB, which accommodates several hours of compressed audio. For very long content like all-day workshops, consider splitting into logical segments.

### What AI model generates the summaries?

Summary generation uses the language model configured in your [environment file](getting-started.md#step-3-configure-your-api-keys). Customize summaries with [AI prompts](admin-guide/prompts.md) - through a local LLM endpoint or a Cloud provider like OpenAI or OpenRouter. The model choice affects [summary quality](features.md#automatic-summarization), cost, and processing speed. Monitor performance in [system statistics](admin-guide/statistics.md).

### Can I use different models for chat and summaries?

Yes! You can configure a separate model specifically for real-time chat interactions while using a different model for background tasks like summarization. This is useful for:

- **Different service tiers**: Use a faster, premium model for interactive chat while using a budget model for background processing
- **Cost optimization**: Use cheaper models for summarization while keeping high-quality responses for chat
- **Speed optimization**: Prioritize low latency for chat while accepting slower processing for summaries

Configure this using the optional `CHAT_MODEL_*` environment variables. See the [Model Configuration](admin-guide/model-configuration.md#separate-chat-model-configuration) guide for details.

## Privacy and Security

### Is my data really private?

When self-hosted properly, your audio and transcriptions never leave your server. However, the transcription and summarization APIs (OpenAI, OpenRouter) do process your content on their servers. For complete privacy, you'd need to use local models for both transcription and summarization, which requires significant computational resources.

### Can I use Speakr for confidential business meetings?

Yes, with appropriate precautions. Self-hosting keeps data under your control, but consider your API provider's data policies. OpenAI and OpenRouter have different data retention and usage policies. For maximum security, use local transcription and summarization models, though this requires powerful hardware and technical expertise.

### Are share links secure?

[Share links](user-guide/sharing.md) use cryptographically secure random tokens that are impossible to guess. Manage shared recordings from the [sharing dashboard](user-guide/sharing.md#managing-your-shared-recordings). However, anyone with the link can access the shared content without authentication. Treat share links like passwords - only send them through secure channels and revoke access when no longer needed. For sensitive content, consider alternative sharing methods that require authentication.

### Who can see my recordings?

Only you can see your recordings by default. [Admin users](admin-guide/user-management.md) cannot directly view other users' recordings through the interface, though they can monitor [usage patterns](admin-guide/statistics.md), though they have database access that could theoretically allow it. Shared recordings are accessible to anyone with the share link. Other users on the same Speakr instance cannot see your recordings unless you explicitly share them.

## Features and Functionality

### What is Ask Ambrose?

[Ask Ambrose](user-guide/inquire-mode.md) is Speakr's semantic search feature that lets you find information across all your recordings using natural language questions. The [vector store](admin-guide/vector-store.md) must be configured for this to work. Instead of searching for exact keywords, you can ask questions like "What did we decide about the marketing budget?" and get relevant excerpts from any recording that discussed that topic. It uses AI embeddings to understand meaning and context.

### How do speaker profiles work?

When you [identify speakers](user-guide/transcripts.md#speaker-identification) in a transcription by clicking on generic labels (SPEAKER_01, etc.) and assigning names, Speakr saves these as speaker profiles. Manage them in [account settings](user-guide/settings.md#speakers-tab). With **Auto-label** enabled in the Speakers tab of your [account settings](user-guide/settings.md#processing-preferences), new recordings are labeled automatically: against your voice profiles when the backend returns speaker embeddings (WhisperX, or OpenASR from openasr#379 onward with `ASR_RETURN_SPEAKER_EMBEDDINGS=true`), subject to the confidence threshold you choose, or from the conversation context when it returns none. Over time, you build a library of recognized speakers that makes multi-person transcriptions much more useful.

### Can I edit transcriptions after they're generated?

Yes, transcriptions are fully editable. Click the Edit button above any transcription to make corrections. See the [transcripts guide](user-guide/transcripts.md#editing-transcriptions) for editing options. This is particularly useful for fixing misrecognized technical terms, proper names, or correcting speaker assignments. Your edits are preserved - they won't be lost if you regenerate the summary or use the [chat feature](user-guide/transcripts.md). Export edited transcripts using [various formats](user-guide/transcripts.md).

### What export formats are available?

Speakr can export recordings in multiple formats. Copy transcriptions directly to your clipboard for pasting into other applications. Learn about [export options](features.md#export-options) and [sharing](user-guide/sharing.md). Download summaries as Word documents (.docx) or Markdown (.md), and notes as Word documents (.docx); transcripts download as text or Markdown. [Share links](user-guide/sharing.md) provide read-only web access. Configure what's visible in [share settings](user-guide/sharing.md#creating-a-share-link). The chat history can also be exported for documentation purposes.

## Troubleshooting

### Why is transcription taking so long?

Several factors affect transcription speed - file size, API service load, network speed, and model selection. Large files naturally take longer. API services can slow down during peak usage. Slow internet connections create bottlenecks uploading audio. Using larger, more accurate models like Whisper Large takes longer than smaller models.

### My recordings are stuck in "pending" status

This usually means the background processor has stopped or encountered an error. Check the Docker logs for error messages. See the [troubleshooting guide](troubleshooting.md#transcription-never-starts) for details. Monitor processing in the Admin page's **Jobs** tab (the [vector store](admin-guide/vector-store.md) has a tab of its own). Common causes include invalid API keys, exceeded API quotas, or network connectivity issues. Restarting the container often resolves temporary issues. Check your API provider's dashboard for usage limits or billing problems.

### Why are all speakers showing as "UNKNOWN_SPEAKER"?

This is a common issue when speaker diarization isn't configured correctly. Here's how to fix it:

1. **Check ASR_ENGINE**: Ensure you're using `ASR_ENGINE=whisperx` in your ASR container, not `faster_whisper`
2. **Verify ASR_DIARIZE**: `ASR_BASE_URL` enables ASR mode automatically, and diarization is on by default for ASR endpoints; set `ASR_DIARIZE=true` explicitly in your .env file if speakers aren't being detected
3. **HuggingFace Token**: The ASR container needs a valid `HF_TOKEN` environment variable for downloading diarization models
4. **Docker networking**: If containers are in the same docker-compose, use the container name (e.g., `http://whisper-asr:9000`), not localhost or external IPs
5. **Check logs**: Look for pyannote/VAD messages in your ASR container logs to confirm diarization is active

The ASR service should return speaker labels like "SPEAKER_00", "SPEAKER_01" in the transcription. You can then [identify these speakers](user-guide/transcripts.md#speaker-identification) with real names.

### Why can't I share recordings?

[Sharing](user-guide/sharing.md) needs public sharing enabled by your administrator, permission on your account to share publicly, and an HTTPS address for the instance. The link is refused when it would not be an HTTPS link. Check [sharing requirements](user-guide/sharing.md#requirements-for-sharing) and [troubleshooting](troubleshooting.md#sharing-links-dont-work). Speakr does not check whether the instance is reachable from the internet, so a link from a LAN-only instance works for people on that network and not outside it. If creation succeeds but recipients cannot open the link, check that `APP_BASE_URL` matches the address people actually use and that the deployment is reachable from where they are.

### The interface is slow with large transcriptions

Browsers struggle displaying very large amounts of text, especially in the bubble view with speaker diarization. For recordings over 2 hours, consider using the simple view instead of bubble view. Clear your browser cache if performance degrades over time. Breaking very long recordings into segments improves both performance and usability.

## Best Practices

### How should I organize my recordings?

Develop a consistent [tagging system](user-guide/settings.md#tag-management-tab) early. Create tags for different projects, meeting types, or clients. Tags can include [custom prompts](admin-guide/prompts.md) for specialized processing. Use descriptive titles that will help you find recordings months later. Add notes immediately after recordings while context is fresh. Regular maintenance - archiving old recordings and cleaning up test files - keeps your library manageable.

### Do I need to inform people they're being recorded?

Legal requirements vary by jurisdiction. Many regions require explicit consent from all parties being recorded. Speakr includes a configurable [recording disclaimer](admin-guide/system-settings.md#recording-disclaimer) feature. See [compliance considerations](troubleshooting.md#recording-disclaimer-for-legal-compliance). Set appropriate legal text that displays before recordings start. Consult local laws to ensure compliance - this is especially important in regions with strict recording laws like the EU, California, or Australia.

### What's the best audio quality for transcription?

Record in quiet environments when possible. Use a good microphone positioned close to speakers. For meetings, place the recording device centrally where all participants are clearly audible. Avoid background music or TV noise. Higher quality audio not only improves transcription accuracy but also reduces processing time and API costs.

### Certain specialized words don't get transcribed properly. How do I fix this?

This is common with brand names, acronyms, technical jargon, or proper nouns that the transcription model hasn't seen frequently during training. Speakr provides two features to address this:

**Hotwords** let you provide a comma-separated list of terms the transcription engine should prioritize. For example, if "PyAnnote" keeps being transcribed as "piano" or "pie annotate", adding it to your hotwords list biases the model toward the correct spelling.

**Initial prompt** gives the transcription engine broader context about your recording's content, helping it make better word choices when audio is ambiguous.

You can set these at multiple levels, from most to least priority:

1. **Per-upload** - In the Advanced ASR Options when uploading
2. **Per-tag** - In tag settings (applied automatically when that tag is selected)
3. **Per-folder** - In folder settings (applied to all recordings in that folder)
4. **Per-user** - In [Account Settings → Prompt Options](user-guide/settings.md#transcription-hints) (your personal defaults)

!!! note "ASR Service Compatibility"
    Hotwords and initial prompt are fully supported by [WhisperX ASR](admin-guide/whisperx-setup.md). For OpenAI connectors, hotwords and the initial prompt are combined into the prompt field for most models; `gpt-transcribe` takes hotwords as a dedicated `keywords` list instead, and `gpt-4o-transcribe-diarize` ignores hotwords and the initial prompt. The community `whisper-asr-webservice` by ahmetoner supports `initial_prompt` but does not currently expose a `hotwords` parameter through its API.

### How can I maximize transcription accuracy?

Speak clearly and avoid talking over others. Minimize background noise and echo. For technical content, use [hotwords and initial prompts](#certain-specialized-words-dont-get-transcribed-properly-how-do-i-fix-this) to help the transcription engine with domain-specific vocabulary. You can set these through [tags](user-guide/settings.md#transcription-hints-hotwords-initial-prompt), [folders](user-guide/folders.md), or your [personal defaults](user-guide/settings.md#transcription-hints). Users can also set [custom summary prompts](user-guide/settings.md#prompt-options-tab) for their recordings. Use the appropriate [language setting](user-guide/settings.md#language-preferences) rather than relying on auto-detection. Review [language support](features.md#language-support) for best results. For multi-speaker recordings, use the [ASR endpoint](getting-started.md#transcription-service) with appropriate speaker count settings. [Identify speakers](user-guide/transcripts.md#speaker-identification) after transcription for best results.

For Chinese transcription specifically, use the large-v3 model as smaller models may not output Chinese characters correctly. For other languages, test different models to find the best accuracy for your specific language and accent.

### What's the difference between chunking by size vs duration?

Chunking by file size (e.g., CHUNK_LIMIT=20MB) works well for consistent bitrate audio. Chunking by duration (e.g., CHUNK_LIMIT=1400s) is better when your transcription service has time limits, like Azure's 1500-second maximum. Duration-based chunking ensures no chunk exceeds the time limit regardless of file compression or quality.

### Does Speakr compress my audio files?

Yes, by default. Speakr automatically compresses lossless uploads (WAV, AIFF, FLAC) to save storage space. A typical 500MB WAV file becomes roughly 50MB after compression - a 90% reduction. This happens transparently when you upload.

**What gets compressed:**

- WAV, AIFF and FLAC files (uncompressed/lossless formats), unless the target codec (`AUDIO_CODEC`, `mp3` by default) is the format the file is already in

**What stays unchanged:**

- Already-compressed formats: MP3, AAC, OGG, M4A, etc.
- These are never re-encoded to avoid quality loss

**Configuration options** (in your `.env` file):
```bash
AUDIO_COMPRESS_UPLOADS=true   # Enable/disable (default: true)
AUDIO_CODEC=mp3               # mp3, flac, or opus (default: mp3)
AUDIO_BITRATE=128k            # For lossy codecs (default: 128k)
```

If you need to preserve original audio quality, set `AUDIO_CODEC=flac` for lossless compression, or set `AUDIO_COMPRESS_UPLOADS=false` to disable compression entirely.

### Which audio codec should I choose?

The three codec options serve different needs:

| Codec | Type | Size Reduction | Best For |
|-------|------|----------------|----------|
| **mp3** | Lossy | ~90% from WAV | General use, maximum storage savings |
| **flac** | Lossless | ~50-70% from WAV | Archival, when quality preservation matters |
| **opus** | Lossy | ~90% from WAV | Speech-focused recordings, modern systems |

For most users, the default **mp3 at 128k** provides excellent quality for speech while maximizing storage savings. If you're archiving important recordings and want to preserve full audio fidelity, use **flac**. The **opus** codec is efficient for speech but has slightly less universal compatibility than MP3.

### What if my transcription service doesn't support certain codecs?

Some self-hosted transcription services (like vLLM-hosted Whisper) don't support all audio codecs. If you're getting "format not recognised" errors, you can exclude specific codecs from Speakr's supported list:

```bash
AUDIO_UNSUPPORTED_CODECS=opus,vorbis
```

Files using these codecs will be automatically converted to your target format before transcription. See the [troubleshooting guide](troubleshooting.md#format-not-recognised-errors) for more details.

### Can I store audio files in S3 or MinIO instead of local disk?

Yes. Set `FILE_STORAGE_BACKEND=s3` in your `.env` and configure the S3 connection variables (`S3_BUCKET_NAME`, `S3_ENDPOINT_URL`, etc.). Speakr will store new uploads in S3 and serve audio via short-lived presigned URLs instead of streaming through the backend. Existing local recordings continue to work — the system reads from both backends based on each recording's storage locator. See the [installation guide](getting-started/installation.md#file-storage-backend-local-s3-compatible) for full configuration and the [migration guide](admin-guide/migration-guide.md#migrating-audio-files-to-s3) for moving existing files to S3.

### What happens to existing recordings when I switch to S3 storage?

Nothing breaks. Existing local recordings keep working as before — Speakr reads from both local and S3 storage simultaneously. Only **new** uploads go to S3 after you change `FILE_STORAGE_BACKEND=s3`. To migrate historical files, use the provided migration scripts: first normalize legacy paths with `scripts/migrate_local_paths_to_local_locator.py`, then move files to S3 with `scripts/migrate_local_recordings_to_s3.py`. Both scripts support `--dry-run` and are idempotent.

---

Return to [Home](index.md) →