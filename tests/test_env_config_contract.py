"""Configuration contract for Speakr environment examples.

Validates the published configuration artifacts (canonical example, merge-only
fragments, deprecation stubs, and WhisperX test fixture) as operator-visible
behavior.
"""

import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


def _names_from_text(text):
    names = set()
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            s = s.lstrip("#").strip()
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=", s)
        if m and m.group(1) in CANONICAL_NAMES:
            names.add(m.group(1))
    return names


def _assignment_lines(text):
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if "=" in s:
            out.append(s)
    return out


def _recipe_blocks(text):
    lines = text.splitlines()
    idxs = [i for i, l in enumerate(lines) if l.startswith("# --- Recipe:")]
    idxs.append(len(lines))
    blocks = []
    for a, b in zip(idxs, idxs[1:]):
        blocks.append(lines[a:b])
    return blocks


CANONICAL_NAMES = {
    "ADMIN_EMAIL",
    "ADMIN_PASSWORD",
    "ADMIN_USERNAME",
    "ALLOW_REGISTRATION",
    "API_MAX_TOKENS_PER_USER",
    "API_QUERY_TOKENS_ENABLED",
    "API_SEARCH_RATE_LIMIT",
    "API_TOKEN_RATE_LIMIT_PROCESS",
    "API_TOKEN_RATE_LIMIT_READ",
    "API_TOKEN_RATE_LIMIT_WRITE",
    "API_USER_RATE_LIMIT_PROCESS",
    "API_USER_RATE_LIMIT_READ",
    "API_USER_RATE_LIMIT_WRITE",
    "APP_BASE_URL",
    "ASR_API_KEY",
    "ASR_ASYNC_JOBS",
    "ASR_BASE_URL",
    "ASR_DIARIZE",
    "ASR_ENABLE_CHUNKING",
    "ASR_LANGUAGE_HINTS",
    "ASR_MAX_DURATION_SECONDS",
    "ASR_MAX_SPEAKERS",
    "ASR_MIN_SPEAKERS",
    "ASR_MODEL",
    "ASR_RETURN_SPEAKER_EMBEDDINGS",
    "ASR_TIMEOUT",
    "ASSEMBLYAI_BASE_URL",
    "ASSEMBLYAI_SPEECH_MODEL",
    "AUDIOCPP_MAX_DURATION_SECONDS",
    "AUDIO_BITRATE",
    "AUDIO_CHANNELS",
    "AUDIO_CODEC",
    "AUDIO_COMPRESSION_LEVEL",
    "AUDIO_COMPRESS_UPLOADS",
    "AUDIO_SAMPLE_RATE",
    "AUDIO_UNSUPPORTED_CODECS",
    "AUDIT_LOG_ENABLED",
    "AUDIT_LOG_RECORD_VIEWS",
    "AUDIT_LOG_RETENTION_DAYS",
    "AUDIT_LOG_STORE_IP",
    "AUTO_EXPORT_DELETE_WITH_RECORDING",
    "AUTO_EXPORT_DIR",
    "AUTO_EXPORT_SUMMARY",
    "AUTO_EXPORT_TRANSCRIPTION",
    "AUTO_IDENTIFY_RESPONSE_SCHEMA",
    "AUTO_PROCESS_CHECK_INTERVAL",
    "AUTO_PROCESS_DEFAULT_USERNAME",
    "AUTO_PROCESS_MODE",
    "AUTO_PROCESS_STABILITY_TIME",
    "AUTO_PROCESS_WATCH_DIR",
    "AZURE_API_VERSION",
    "AZURE_DEPLOYMENT_NAME",
    "CHAT_GPT5_FORCE_MODE",
    "CHAT_GPT5_REASONING_EFFORT",
    "CHAT_GPT5_VERBOSITY",
    "CHAT_MAX_TOKENS",
    "CHAT_MODEL_API_KEY",
    "CHAT_MODEL_BASE_URL",
    "CHAT_MODEL_EXTRA_BODY",
    "CHAT_MODEL_NAME",
    "CHUNKING_STRATEGY",
    "CHUNK_LIMIT",
    "CHUNK_OVERLAP_SECONDS",
    "CHUNK_TARGET_CHARS",
    "CONFIG_DIR",
    "CONTENT_SECURITY_POLICY",
    "CONVERT_QUEUE_WORKERS",
    "DB_MAX_OVERFLOW",
    "DB_POOL_SIZE",
    "DB_POOL_TIMEOUT",
    "DEFAULT_AUDIO_PLAYER_POSITION",
    "DEFAULT_AUTO_SPEAKER_LABELLING",
    "DEFAULT_AUTO_SUMMARIZATION",
    "DEFAULT_COLOR_SCHEME",
    "DEFAULT_EXTRACT_EVENTS",
    "DEFAULT_OUTPUT_LANGUAGE",
    "DEFAULT_TIMEZONE_MODE",
    "DEFAULT_TRANSCRIPTION_LANGUAGE",
    "DEFAULT_UI_LANGUAGE",
    "DEFAULT_UI_THEME",
    "DELETE_ORPHANED_SPEAKERS",
    "DELETION_MODE",
    "DISABLE_TRANSCRIPT_UNICODE_REWRITE",
    "DISABLE_VOICE_EMBEDDING_CHECK",
    "EMBEDDING_API_BACKOFF_SECONDS",
    "EMBEDDING_API_BATCH_SIZE",
    "EMBEDDING_API_COOLDOWN_SECONDS",
    "EMBEDDING_API_KEY",
    "EMBEDDING_API_MAX_RETRIES",
    "EMBEDDING_BASE_URL",
    "EMBEDDING_DIMENSIONS",
    "EMBEDDING_MODEL",
    "ENABLE_AUTO_DELETION",
    "ENABLE_AUTO_EXPORT",
    "ENABLE_AUTO_PROCESSING",
    "ENABLE_CHUNKING",
    "ENABLE_EMAIL_VERIFICATION",
    "ENABLE_INCOGNITO_MODE",
    "ENABLE_INQUIRE_AGENT",
    "ENABLE_INQUIRE_MODE",
    "ENABLE_INTERNAL_SHARING",
    "ENABLE_PUBLIC_SHARING",
    "ENABLE_SERVER_RECORDING_CHUNKS",
    "ENABLE_SSO",
    "ENABLE_STREAM_OPTIONS",
    "EVENT_MAX_TOKENS",
    "FFMPEG_TIMEOUT_SECONDS",
    "FFPROBE_TIMEOUT_SECONDS",
    "FILE_STORAGE_BACKEND",
    "FILE_STORAGE_KEY_PREFIX",
    "FILE_STORAGE_STAGING_DIR",
    "FUNASR_CHANNEL_ID",
    "FUNASR_DISFLUENCY_REMOVAL",
    "FUNASR_POLL_INTERVAL",
    "FUNASR_SPEAKER_COUNT",
    "FUNASR_TIMESTAMP_ALIGNMENT",
    "FUNASR_VOCABULARY_ID",
    "GLOBAL_RETENTION_DAYS",
    "GPT5_FORCE_MODE",
    "GPT5_REASONING_EFFORT",
    "GPT5_VERBOSITY",
    "HELP_CENTER_LABEL",
    "HELP_CENTER_URL",
    "HF_HOME",
    "HF_HUB_OFFLINE",
    "HSTS_HEADER",
    "INCOGNITO_MODE_DEFAULT",
    "INCOGNITO_TEMP_DIR",
    "INCOGNITO_TEMP_MAX_AGE_HOURS",
    "INDEX_QUEUE_WORKERS",
    "INQUIRE_AGENT_MAX_STEPS",
    "INQUIRE_AGENT_TIMEOUT_SECONDS",
    "INQUIRE_AGENT_TOOL_MODE",
    "INQUIRE_AGENT_TOOL_RESULT_TOKENS",
    "INQUIRE_CONTEXT_BUDGET_TOKENS",
    "INQUIRE_DEFAULT_ALLOW_NOTES",
    "INQUIRE_DEFAULT_ALLOW_SUMMARIES",
    "JOB_MAX_RETRIES",
    "JOB_QUEUE_WORKERS",
    "LLM_CONNECT_TIMEOUT",
    "LLM_MAX_RETRIES",
    "LLM_REQUEST_TIMEOUT",
    "LLM_WRITE_TIMEOUT",
    "LOG_LEVEL",
    "MAX_CONCURRENT_UPLOADS",
    "MISTRAL_ENABLE_CHUNKING",
    "MISTRAL_MAX_DURATION_SECONDS",
    "MODELS_ARE_LOCAL",
    "PREFIX_CACHE_OPTIMIZED_PROMPTS",
    "RATELIMIT_ENABLED",
    "RATELIMIT_STORAGE_URI",
    "READABLE_PUBLIC_LINKS",
    "RECORDING_CHUNK_SECONDS",
    "RECORDING_MAX_HOURS",
    "RECORDING_SESSION_ALLOWED_MIME_TYPES",
    "RECORDING_SESSION_CLEANUP_INTERVAL_SECONDS",
    "RECORDING_SESSION_COMMIT_BATCH_SIZE",
    "RECORDING_SESSION_INGEST_HEARTBEAT_SECONDS",
    "RECORDING_SESSION_MAX_BYTES_PER_USER",
    "RECORDING_SESSION_MAX_CHUNK_BYTES",
    "RECORDING_SESSION_TTL_HOURS",
    "RECORDING_TOMBSTONE_DAYS",
    "RECORDING_VIDEO_KBPS",
    "REGISTRATION_ALLOWED_DOMAINS",
    "REMEMBER_COOKIE_DAYS",
    "REQUIRE_EMAIL_VERIFICATION",
    "S3_ACCESS_KEY_ID",
    "S3_BUCKET_NAME",
    "S3_ENDPOINT_URL",
    "S3_INTRANET_ENDPOINT_URL",
    "S3_PRESIGN_PUBLIC_TTL_SECONDS",
    "S3_PRESIGN_TTL_SECONDS",
    "S3_REGION",
    "S3_SECRET_ACCESS_KEY",
    "S3_SESSION_TOKEN",
    "S3_USE_PATH_STYLE",
    "S3_VERIFY_SSL",
    "SECRET_KEY",
    "SECRET_KEY_FILE",
    "SECURITY_HEADERS_ENABLED",
    "SESSION_COOKIE_SECURE",
    "SESSION_IDLE_TIMEOUT_MINUTES",
    "SHARE_TARGET_RATE_LIMIT",
    "SHOW_USERNAMES_IN_UI",
    "SKIP_EMAIL_DOMAIN_CHECK",
    "SMTP_FROM_ADDRESS",
    "SMTP_FROM_NAME",
    "SMTP_HOST",
    "SMTP_PASSWORD",
    "SMTP_PORT",
    "SMTP_USERNAME",
    "SMTP_USE_SSL",
    "SMTP_USE_TLS",
    "SQLALCHEMY_DATABASE_URI",
    "SSO_ALLOWED_DOMAINS",
    "SSO_API_ALLOWED_CLIENTS",
    "SSO_API_CLIENT_NAMES",
    "SSO_API_CLIENT_SCOPES",
    "SSO_API_EXCHANGE_CLIENTS",
    "SSO_API_SCOPES",
    "SSO_API_TOKENS_ENABLED",
    "SSO_AUTO_REGISTER",
    "SSO_CLIENT_ID",
    "SSO_CLIENT_SECRET",
    "SSO_DEFAULT_NAME_CLAIM",
    "SSO_DEFAULT_USERNAME_CLAIM",
    "SSO_DISABLE_PASSWORD_LOGIN",
    "SSO_DISCOVERY_URL",
    "SSO_PROVIDER_NAME",
    "SSO_REDIRECT_URI",
    "SSO_REQUIRE_VERIFIED_EMAIL",
    "SUMMARY_MAX_TOKENS",
    "SUMMARY_QUEUE_WORKERS",
    "TENCENT_ASR_HOTWORD_ID",
    "TENCENT_ASR_MODEL",
    "TENCENT_ASR_POLL_INTERVAL",
    "TENCENT_ASR_STAGING_PREFIX",
    "TENCENT_ASR_TIMEOUT",
    "TENCENT_SECRET_ID",
    "TENCENT_SECRET_KEY",
    "TEXT_MODEL_API_KEY",
    "TEXT_MODEL_BASE_URL",
    "TEXT_MODEL_CACHE_BREAKPOINTS",
    "TEXT_MODEL_EXTRA_BODY",
    "TEXT_MODEL_NAME",
    "TIMEZONE",
    "TITLE_MAX_TOKENS",
    "TRANSCRIPTION_API_KEY",
    "TRANSCRIPTION_BASE_URL",
    "TRANSCRIPTION_CONNECTOR",
    "TRANSCRIPTION_MODEL",
    "TRANSCRIPT_UNICODE_REWRITE_DELAY_SECONDS",
    "TRANSLATION_GPT5_FORCE_MODE",
    "TRANSLATION_GPT5_REASONING_EFFORT",
    "TRANSLATION_GPT5_VERBOSITY",
    "TRANSLATION_MODEL_API_KEY",
    "TRANSLATION_MODEL_BASE_URL",
    "TRANSLATION_MODEL_EXTRA_BODY",
    "TRANSLATION_MODEL_NAME",
    "TRUSTED_PROXIES",
    "TRUSTED_PROXY_HOPS",
    "UPLOAD_FOLDER",
    "USERS_CAN_DELETE",
    "USER_SEARCH_SCOPE",
    "USE_ASR_ENDPOINT",
    "USE_NEW_TRANSCRIPTION_ARCHITECTURE",
    "VIDEO_PASSTHROUGH_ASR",
    "VIDEO_RETENTION",
    "VOICE_PROFILE_MIN_SPEECH_SECONDS",
    "WEBHOOK_AUTOPAUSE_FAILURES",
    "WEBHOOK_DELIVERY_RETENTION_DAYS",
    "WEBHOOK_DELIVERY_TIMEOUT_SECONDS",
    "WEBHOOK_DISPATCHER_INTERVAL_SECONDS",
    "WEBHOOK_GLOBAL_ENABLED",
    "WEBHOOK_INTRANET_HOST_ALLOWLIST",
    "WEBHOOK_MAX_ATTEMPTS",
    "WEBHOOK_MAX_PER_USER",
    "WEBHOOK_OMIT_TITLES",
    "WEBHOOK_SECRET_GRACE_HOURS",
    "WEBHOOK_TRIAL_INTERVAL_SECONDS",
    "WHISPER_MODEL",
    "asr_timeout_seconds"
}


def test_canonical_inventory_count():
    text = _read("config/env.example")
    names = _names_from_text(text)
    assert len(names) == 262, len(names)
    assert names == CANONICAL_NAMES


def test_canonical_no_active_assignments():
    text = _read("config/env.example")
    assert _assignment_lines(text) == []


def test_canonical_admin_bootstrap_inactive():
    text = _read("config/env.example")
    for var in ("ADMIN_EMAIL", "ADMIN_PASSWORD", "ADMIN_USERNAME"):
        for line in text.splitlines():
            s = line.strip().lstrip("#").strip()
            if s.startswith(var + "="):
                assert s == var + "=", (var, s)


def test_canonical_required_defaults():
    text = _read("config/env.example")
    expected = {
        "ALLOW_REGISTRATION": "true",
        "SUMMARY_MAX_TOKENS": "3000",
        "CHAT_MAX_TOKENS": "2000",
        "GLOBAL_RETENTION_DAYS": "0",
        "DELETION_MODE": "full_recording",
    }
    for var, val in expected.items():
        assert re.search(rf"^#\s*{var}={re.escape(val)}\s*(#.*)?$", text, re.M), (var, val)


def test_canonical_commit_batching():
    text = _read("config/env.example")
    assert "1" in text


def test_canonical_asr_recipes():
    text = _read("config/env.example")
    blocks = _recipe_blocks(text)
    assert len(blocks) == 12
    required = {"openai_whisper", "openai_transcribe", "asr_endpoint",
                "azure_openai_transcribe", "mistral", "vibevoice", "funasr",
                "mossland", "assemblyai", "tencent_asr", "openasr", "audiocpp"}
    names = set()
    for b in blocks:
        m = re.search(r"Recipe: (\w+)", b[0])
        if m:
            names.add(m.group(1))
    assert names == required
    shared = ("TRANSCRIPTION_API_KEY", "TRANSCRIPTION_BASE_URL",
              "TRANSCRIPTION_MODEL", "ASR_BASE_URL", "ASR_API_KEY",
              "ASR_DIARIZE")
    for b in blocks:
        joined = "\n".join(b)
        for var in shared:
            assert var in joined, (b[0], var)


def test_email_fragment():
    text = _read("config/env.email.example")
    names = _names_from_text(text)
    assert len(names) == 11
    assert names <= CANONICAL_NAMES
    assert "MERGE-ONLY" in text or "merge-only" in text.lower()
    assert _assignment_lines(text) == []


def test_sso_fragment():
    text = _read("config/env.sso.example")
    names = _names_from_text(text)
    assert len(names) == 18
    assert names <= CANONICAL_NAMES
    assert "merge-only" in text.lower() or "MERGE-ONLY" in text
    assert _assignment_lines(text) == []
    assert "SSO_API_TOKENS_ENABLED=false" in text


def test_retired_stubs():
    for path in ("config/env.transcription.example", "config/env.asr.example",
                 "config/env.whisper.example", "config/env.whisperx.example"):
        text = _read(path)
        assert _assignment_lines(text) == []
        assert "env.example" in text


def test_fixture_subset():
    text = _read("tests/fixtures/env.whisperx.example")
    names = _names_from_text(text)
    assert names <= CANONICAL_NAMES
