---
layout: default
title: WhisperX ASR Setup
parent: Admin Guide
nav_order: 8
---

# WhisperX ASR Service Setup

WhisperX is an advanced ASR (Automatic Speech Recognition) service that provides superior speaker diarization and word-level timestamps compared to standard Whisper implementations. This guide covers setting up WhisperX as an alternative ASR backend for Speakr.

## Overview

**WhisperX Benefits:**

- ✅ Better speaker diarization accuracy (Pyannote.audio 4.0)
- ✅ More precise word-level timestamps
- ✅ Improved multi-speaker handling
- ✅ **Voice profile support** with 256-dimensional speaker embeddings
- ✅ Automatic speaker recognition across recordings
- ✅ Active development and updates
- ✅ Production-ready Docker deployment

**vs. Standard Whisper ASR:**

- Standard: Simple, lightweight, good for single speakers, no voice profiles
- WhisperX: Advanced diarization, voice profiles, better for meetings/conversations

## Prerequisites

### Hardware Requirements

**Minimum:**

- NVIDIA GPU with 8GB+ VRAM (RTX 3060, RTX 2080, etc.)
- 16GB RAM
- 50GB free disk space

**Recommended:**

- NVIDIA GPU with 16GB+ VRAM (RTX 3080, RTX 4080, A100)
- 32GB RAM
- 100GB SSD storage

### Software Requirements

- Docker and Docker Compose
- NVIDIA Container Toolkit
- Hugging Face account with model access

## Quick Start

### 1. Get the WhisperX Service

The WhisperX ASR service is maintained in a separate repository:

```bash
# Clone the WhisperX ASR service
git clone https://github.com/murtaza-nasir/whisperx-asr-service.git
cd whisperx-asr-service
```

### 2. Configure Hugging Face Access

**Complete ALL steps below to enable speaker diarization:**

#### Step 1: Create Account
- Visit: [https://huggingface.co/join](https://huggingface.co/join)
- Sign up with your email

#### Step 2: Accept Model Agreements (CRITICAL - ALL THREE REQUIRED)

You must accept agreements for **all three models** used by the diarization pipeline:

1. **Main diarization model:**
    - [https://huggingface.co/pyannote/speaker-diarization-community-1](https://huggingface.co/pyannote/speaker-diarization-community-1)

2. **Segmentation model:**
    - [https://huggingface.co/pyannote/segmentation-3.0](https://huggingface.co/pyannote/segmentation-3.0)

3. **Speaker diarization 3.1:**
    - [https://huggingface.co/pyannote/speaker-diarization-3.1](https://huggingface.co/pyannote/speaker-diarization-3.1)

For each model:

- Click the **"Agree and access repository"** button
- Fill out form (Company/university: your organization, Use case: "Meeting note taker")
- Submit (approval is instant)

#### Step 3: Generate Access Token
- Visit: [https://huggingface.co/settings/tokens](https://huggingface.co/settings/tokens)
- Click **"New token"**
- Name: `whisperx-diarization`
- Permission: **Read**
- Click **"Generate token"**
- Copy the token (starts with `hf_...`)

**⚠️ Important:** You MUST accept the model agreement in Step 2. Without this, you'll get "403 Access Denied" errors even with a valid token.

### 3. Set Up Environment

```bash
# Copy example configuration
cp .env.example .env

# Edit and add your Hugging Face token
nano .env
```

Update `.env`:
```bash
HF_TOKEN=hf_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
DEVICE=cuda
COMPUTE_TYPE=float16
BATCH_SIZE=16
```

### 4. Deploy the Service

```bash
# Build Docker image
docker compose build

# Start service
docker compose up -d

# Check logs
docker compose logs -f
```

### 5. Test the Service

```bash
# Health check
curl http://localhost:9000/health

# Should return:
{
  "status": "healthy",
  "device": "cuda",
  "loaded_models": []
}
```

## Integration with Speakr

### Same Machine Deployment

If WhisperX is running on the same machine as Speakr:

Update Speakr's `.env` file:

```bash
# Point to WhisperX service; ASR mode is enabled automatically
ASR_BASE_URL=http://whisperx-asr-api:9000

# Enable voice profile features (speaker embeddings)
ASR_RETURN_SPEAKER_EMBEDDINGS=true
```

> **Important:** The `ASR_RETURN_SPEAKER_EMBEDDINGS=true` setting is required to enable voice profile features. This setting is supported by WhisperX and by OpenASR servers from openasr#379 onward, and should not be enabled when using the basic OpenAI Whisper ASR Webservice.

Restart Speakr:

```bash
docker compose restart
```

### Separate GPU Machine Deployment

If WhisperX is on a dedicated GPU server:

**On GPU Machine:**

1. Expose service to network in `docker-compose.yml`:
    ```yaml
    ports:
     - "0.0.0.0:9000:9000"
    ```

2. Configure firewall:
    ```bash
    sudo ufw allow 9000/tcp
    ```

**On Speakr Machine:**

Update Speakr's `.env`:

```bash
# Point to the GPU machine; ASR mode is enabled automatically
ASR_BASE_URL=http://GPU_MACHINE_IP:9000
ASR_RETURN_SPEAKER_EMBEDDINGS=true
```

Replace `GPU_MACHINE_IP` with actual IP address.

### API Key

From version 0.5.3, the WhisperX ASR service can require an API key. The key is optional, and recommended when port 9000 can be reached from other machines.

1. Set `API_KEY` in the `.env` file of the WhisperX service and recreate its container. A long random value can be created with `openssl rand -hex 32`.
2. Enter the same key in Speakr, in one of two places:
    - **In `.env`:** set `ASR_API_KEY`, or set `ASR_API_KEY_FILE` to the path of a mounted file that contains the key. Recreate the container.
    - **In the admin settings:** open the model in **System settings > Transcription models** and enter the key in the **API key** field. No restart is needed.
3. Select **Test connection**. The result states whether a key is required and whether the key was accepted.

```bash
ASR_BASE_URL=http://GPU_MACHINE_IP:9000
ASR_API_KEY=the_key_of_the_service
```

The key is sent as `Authorization: Bearer <key>` with every request to the service. The same setting is used for a compatible service behind a reverse proxy that checks a bearer token. Without a key, no such header is sent.

- **The key is stored for one address.** A stored key is removed when the base URL of the model is changed. `ASR_API_KEY` is sent only to the address in `ASR_BASE_URL`.
- **Redirects are not followed.** Enter the final address as the base URL, for example the `https://` address of a proxy that redirects from `http://`.
- **The key is not encrypted over `http://`.** On a network that is not trusted, place the service behind a proxy with HTTPS.
- **A missing or wrong key is not retried.** The recording is marked failed and can be reprocessed after the key is corrected.

If `ASR_API_KEY` is already set in `.env` and was ignored in earlier releases, the key is now sent to the service. Remove the variable when a key is not required.

### Asynchronous Jobs

From version 0.5.0, the WhisperX ASR service has an asynchronous jobs API, which is advertised in `/health`. The API is used automatically: the audio is submitted as a job, the job is polled until it is done, and the transcript is deleted from the service once it has been fetched. After a dropped connection or a restart of Speakr, the saved job is polled again, and the transcription is not lost. For older versions of the service, the synchronous `/asr` request is used as before.

To keep the synchronous request with a current service, set `ASR_ASYNC_JOBS=false` in `.env` or turn off `asr_async_jobs` in System Settings. See [Asynchronous WhisperX Jobs](system-settings.md#asynchronous-whisperx-jobs) for the details.

## Configuration

### Performance Tuning

Edit WhisperX service `.env`:

**High-End GPU (RTX 3080+, A100):**
```bash
BATCH_SIZE=32
COMPUTE_TYPE=float16
```

**Mid-Range GPU (RTX 3060, RTX 2080):**
```bash
BATCH_SIZE=16
COMPUTE_TYPE=float16
```

**Low-End GPU (GTX 1660, RTX 2060):**
```bash
BATCH_SIZE=8
COMPUTE_TYPE=int8
```

### Model Selection

Speakr sends a model with each request when one is configured: the model chosen at upload, a tag's or folder's default transcription model, or the default transcription model set by an administrator. When none of these is set, the request names no model and the service uses its own default.

On whisperx-asr-service, that default is `PRELOAD_MODEL`, the model it also loads at startup. If `PRELOAD_MODEL` is empty, including when the service's `.env` omits it under Docker Compose, requests that name no model fail with `Invalid model size ''` on service versions before 0.4.2. Either set `PRELOAD_MODEL` (for example `large-v3`) in the service's `.env`, or choose a default transcription model in Speakr's admin settings. From 0.4.2 the service also accepts `DEFAULT_MODEL`, which sets the default without preloading anything, for a GPU shared with other applications.

Available options:

| Model | Quality | Speed | VRAM Required |
|-------|---------|-------|---------------|
| tiny | Low | Fastest | 1GB |
| base | Low | Very Fast | 1GB |
| small | Medium | Fast | 2GB |
| medium | Good | Moderate | 5GB |
| large-v2 | Excellent | Slow | 10GB |
| large-v3 | Best | Slow | 10GB |

**Recommendation:** Use `large-v3` for best quality, `small` for speed.

## Custom Vocabulary & Transcription Hints

WhisperX supports both **hotwords** and **initial_prompt** parameters to improve transcription accuracy for domain-specific content.

- **Hotwords** - Comma-separated terms the model should prioritize (brand names, acronyms, jargon). Passed as the `hotwords` query parameter to the ASR endpoint.
- **Initial Prompt** - Context text that guides the model's word choices. Passed as the `initial_prompt` query parameter.

Set these at any level in Speakr: per-user defaults, per-tag, per-folder, or per-upload in the Advanced ASR options. See the [Custom Vocabulary feature docs](../features.md#custom-vocabulary-transcription-hints) for details on the precedence hierarchy.

!!! note "ASR Service Compatibility"
    The WhisperX ASR service (`learnedmachine/whisperx-asr-service`) fully supports both `hotwords` and `initial_prompt` parameters. The community `whisper-asr-webservice` by ahmetoner supports `initial_prompt` but does not currently expose a `hotwords` parameter through its API.

## Speaker Diarization

WhisperX provides superior speaker diarization compared to standard implementations.

### Settings in Speakr

When uploading or processing recordings:

- **Min speakers:** Minimum expected number of speakers
- **Max speakers:** Maximum expected number of speakers
- Leave blank for automatic detection

**Tips:**

- Set `min_speakers=2` and `max_speakers=6` for typical meetings
- For interviews: `min_speakers=2`, `max_speakers=2`
- For panels: `min_speakers=3`, `max_speakers=8`

### After Transcription

Use Speakr's speaker identification feature to assign real names to detected speakers. WhisperX's improved diarization makes this more accurate.

## Monitoring

### Check Service Health

```bash
# Container status
cd /path/to/whisperx-asr-service
docker compose ps

# View logs
docker compose logs -f

# Check GPU usage
nvidia-smi -l 1
```

### Performance Metrics

Monitor in Speakr's admin interface:

- Transcription times
- Error rates
- Model usage statistics

## Troubleshooting

### WhisperX Service Won't Start

**Check logs:**
```bash
docker compose logs whisperx-asr
```

**Common issues:**

- GPU not accessible: Verify `nvidia-smi` works
- Invalid HF_TOKEN: Check token and model agreements
- Port conflict: Change port in `docker-compose.yml`

### Speakr Can't Connect

**Test connectivity:**
```bash
curl http://ASR_BASE_URL/health
```

**Solutions:**

- Verify firewall rules
- Check network connectivity
- Ensure service is running
- Try IP address instead of hostname

### The API Key Is Required or Not Accepted

With `API_KEY` set on the WhisperX service, requests without the correct key are refused with the status 401. The error of the recording, in its technical details and in the log, is one of these:

| Error | Solution |
|---|---|
| `The transcription service requires an API key (status 401)` | No key is set in Speakr for this address. Enter the key as described under [API Key](#api-key). After a change of the base URL, the key must be entered again. |
| `The transcription service did not accept the API key (status 401)` | The key differs from the one of the service. Enter the key again. |

`/health` is open without a key. Its field `capabilities.api_key_required` states whether a key is required:

```bash
curl http://GPU_MACHINE_IP:9000/health
```

### Slow Processing

**Solutions:**

- Increase `BATCH_SIZE` (if GPU has memory)
- Use smaller model (`small` instead of `large-v3`)
- Disable diarization for faster processing
- Check GPU usage with `nvidia-smi`

### Out of Memory

**Error:** `CUDA out of memory`

**Solutions:**

1. Reduce `BATCH_SIZE`: Set to `8` or `4`
2. Use smaller model
3. Use `COMPUTE_TYPE=int8`
4. Close other GPU applications

### Speaker Diarization Fails

**Check:**

1. HF_TOKEN is set correctly in `.env`
2. Accepted pyannote model agreements
3. Service has internet access (for first-time model download)

**Solutions:**

- Regenerate HF token
- Accept model agreements again
- Check logs for specific errors

If diarization breaks specifically after enabling `HF_HUB_OFFLINE=1`, the container is missing `HF_HOME=/.cache` and the diarization model was never stored in the cache volume. See [Diarization Fails After Enabling Offline Mode](../troubleshooting.md#diarization-fails-after-enabling-offline-mode-whisperx-asr-service).

## Upgrading

### Update WhisperX Service

```bash
cd /path/to/whisperx-asr-service

# Pull latest changes (if using Git)
git pull

# Rebuild image
docker compose build --no-cache

# Restart service
docker compose up -d
```

### Update Models

Models are cached automatically. To use newer models:

```bash
# Remove cache volume
docker compose down -v

# Restart (models will re-download)
docker compose up -d
```

## Performance Benchmarks

Tested on RTX 3080 (10GB VRAM):

| Model | 10min Audio | Processing Time | Real-time Factor |
|-------|-------------|-----------------|------------------|
| small | 10 min | 45 sec | 13x |
| medium | 10 min | 90 sec | 6.7x |
| large-v3 | 10 min | 180 sec | 3.3x |

*With diarization: add ~30% processing time*

## Comparison: WhisperX vs Standard Whisper

| Feature | Standard Whisper | WhisperX |
|---------|-----------------|----------|
| Transcription Quality | Excellent | Excellent |
| Word Timestamps | Good | Excellent |
| Speaker Diarization | Good | Excellent |
| Voice Profiles | ❌ Not supported | ✅ 256-dim embeddings |
| Speaker Recognition | ❌ Manual only | ✅ Automatic matching |
| Setup Complexity | Low | Medium |
| Resource Usage | Lower | Higher |
| Active Development | Moderate | High |
| Production Ready | Yes | Yes |

> **Note:** To enable voice profile features with WhisperX, you must set `ASR_RETURN_SPEAKER_EMBEDDINGS=true` in Speakr's `.env` file. This setting is disabled by default for compatibility with the basic ASR webservice.

## Getting Help

- **Service Documentation:** See WhisperX service README
- **WhisperX Issues:** [GitHub](https://github.com/m-bain/whisperX/issues)
- **Speakr Integration:** Check Speakr logs and admin dashboard

---

For detailed setup instructions, see the [WhisperX Service Setup Guide](https://github.com/murtaza-nasir/whisperx-asr-service/blob/main/SETUP_GUIDE.md).
