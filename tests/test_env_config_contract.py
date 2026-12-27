"""The published environment configuration (#738).

config/env.example is the reference: it documents every
environment variable the code reads, and nothing else. Its active assignments
are the starting configuration, and the same values are set in the supplement
config/env.transcription.example. The supplement files stay usable by the old
download URLs, and none of the files ships an administrator password. The
email, SSO and LDAP files are merge-only supplements to env.example.
"""

import os
import re

from src.utils.secret_env import SECRET_NAMES, file_variable

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

TEMPLATES = ("config/env.transcription.example", "config/env.asr.example",
             "config/env.whisper.example", "config/env.whisperx.example")
MERGE_ONLY_SUPPLEMENTS = ("config/env.email.example", "config/env.sso.example",
             "config/env.ldap.example")

# Documented names the code does not spell out as one string literal.
DOCUMENTED_ELSEWHERE = {
    # token_auth.py builds API_USER_RATE_LIMIT_{kind}.
    "API_USER_RATE_LIMIT_READ", "API_USER_RATE_LIMIT_WRITE", "API_USER_RATE_LIMIT_PROCESS",
    "API_USER_RATE_LIMIT_VOICE",
    # llm_config.py builds {prefix}_GPT5_FORCE_MODE.
    "CHAT_GPT5_FORCE_MODE", "TRANSLATION_GPT5_FORCE_MODE",
    # llm_config.py builds these for the chat and translation roles.
    "CHAT_MODEL_NAME", "TRANSLATION_MODEL_NAME",
    "CHAT_MODEL_EXTRA_BODY", "TRANSLATION_MODEL_EXTRA_BODY",
    "CHAT_GPT5_REASONING_EFFORT", "TRANSLATION_GPT5_REASONING_EFFORT",
    "CHAT_GPT5_VERBOSITY", "TRANSLATION_GPT5_VERBOSITY",
    # Read by the Hugging Face libraries.
    "HF_HOME", "HF_HUB_OFFLINE",
}
# secret_env.py builds {NAME}_FILE for every secret of SECRET_NAMES.
SECRET_FILE_NAMES = {file_variable(name) for name in SECRET_NAMES}
DOCUMENTED_ELSEWHERE |= SECRET_FILE_NAMES

# Names the code reads that are left out of env.example on purpose.
NOT_DOCUMENTED = {
    # Legacy: migrated once into Admin > System Settings > Transcription models.
    "TRANSCRIPTION_MODELS_AVAILABLE", "TRANSCRIPTION_MODEL_LABELS",
    # Legacy chunk size, replaced by CHUNK_LIMIT.
    "CHUNK_SIZE_MB",
    # Read from the gunicorn settings to size the database pool.
    "WEB_CONCURRENCY", "GUNICORN_CMD_ARGS",
    # Debugging aids that keep temporary audio files.
    "PRESERVE_CHUNK_DEBUG", "PRESERVE_TEMP_AUDIO",
    # Internal switches of scripts and tests.
    "SPEAKR_JS_BUNDLE", "SPEAKR_SKIP_BACKGROUND_TASKS",
}

_NAME = re.compile(r"^(?:# ?)?([A-Za-z_][A-Za-z0-9_]*)=", re.M)
_ENV_READ = re.compile(
    r"""(?<![\w.])os\.(?:environ\.get|getenv|environ\[|environ\.setdefault)\(?\s*['"]([A-Za-z_][A-Za-z0-9_]*)['"]""")
_LITERAL = re.compile(r"""['"]([A-Za-z_][A-Za-z0-9_]*)['"]""")


def _read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


def _names(text):
    """Every name assigned in the file, commented out or not."""
    return set(_NAME.findall(text))


def _active(text):
    """The assignments that are not commented out, as {name: value}."""
    values = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        key, value = s.split("=", 1)
        values[key.strip()] = value.split(" #")[0].strip().strip('"').strip("'")
    return values


def _code_files():
    for base in ("src", "scripts"):
        for d, _, files in os.walk(os.path.join(ROOT, base)):
            for f in files:
                if f.endswith((".py", ".sh")):
                    with open(os.path.join(d, f), encoding="utf-8", errors="ignore") as fh:
                        yield base, fh.read()


def _documented_default(text, name):
    """The "Default:" line above the first assignment of name in env.example."""
    lines = text.splitlines()
    pattern = re.compile(rf"^(?:# ?)?{name}=")
    index = next(i for i, line in enumerate(lines) if pattern.match(line))
    for line in reversed(lines[max(0, index - 4):index]):
        m = re.match(r"^# Default: (.*)\.$", line)
        if m:
            return m.group(1)
    return None


def test_every_documented_name_is_read_by_the_code():
    literals = set()
    for _base, text in _code_files():
        literals |= set(_LITERAL.findall(text))
    unknown = _names(_read("config/env.example")) - literals - DOCUMENTED_ELSEWHERE
    assert not unknown, f"documented in config/env.example but not read by the code: {sorted(unknown)}"


def test_every_name_the_code_reads_is_documented():
    read = set()
    for base, text in _code_files():
        if base == "src":
            read |= set(_ENV_READ.findall(text))
    missing = read - _names(_read("config/env.example")) - NOT_DOCUMENTED
    assert not missing, f"read by the code but missing from config/env.example: {sorted(missing)}"


def test_every_secret_file_variable_is_documented_and_nothing_else_has_the_file_form():
    documented = {name for name in _names(_read("config/env.example")) if name.endswith("_FILE")}
    # SECRET_KEY_FILE is the path of the generated session key, not a secret file.
    assert documented - {"SECRET_KEY_FILE"} == SECRET_FILE_NAMES


def test_the_starting_configuration_is_that_of_the_unified_template():
    """A new install from env.example behaves as one from env.transcription.example."""
    assert _active(_read("config/env.example")) == _active(_read("config/env.transcription.example"))


def test_registration_is_closed_and_no_admin_password_ships():
    for path in ("config/env.example",) + TEMPLATES:
        active = _active(_read(path))
        assert active["ALLOW_REGISTRATION"] == "false", path
        assert active["ADMIN_PASSWORD"] == "", path
        assert active["ADMIN_USERNAME"] and active["ADMIN_EMAIL"], path
    for path in ("config/env.example", "config/env.transcription.example"):
        assert _active(_read(path))["REGISTRATION_REQUIRES_APPROVAL"] == "false", path


def test_no_file_shows_a_shared_admin_password():
    for path in ("config/env.example", "README.md", "docs/getting-started.md",
                 "docs/getting-started/installation.md") + TEMPLATES + MERGE_ONLY_SUPPLEMENTS:
        assert "changeme" not in _read(path), path


def test_the_templates_are_working_templates():
    """The old download URLs still give a usable .env."""
    documented = _names(_read("config/env.example"))
    for path in TEMPLATES:
        active = _active(_read(path))
        assert "TEXT_MODEL_BASE_URL" in active, path
        assert set(active) <= documented, (path, sorted(set(active) - documented))


def test_documented_defaults_match_the_code():
    text = _read("config/env.example")
    expected = {
        "ALLOW_REGISTRATION": "true",
        "REGISTRATION_REQUIRES_APPROVAL": "false",
        "SUMMARY_MAX_TOKENS": "3000",
        "CHAT_MAX_TOKENS": "2000",
        "GLOBAL_RETENTION_DAYS": "0",
        "DELETION_MODE": "full_recording",
        "RECORDING_SESSION_COMMIT_BATCH_SIZE": "1",
        "EMBEDDING_API_COOLDOWN_SECONDS": "30",
        "TEXT_MODEL_NAME": "openai/gpt-3.5-turbo",
    }
    for name, value in expected.items():
        assert _documented_default(text, name) == value, name


def test_the_asr_recipes():
    lines = _read("config/env.example").splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith("# --- Recipe:")]
    blocks = [lines[a:b] for a, b in zip(starts, starts[1:] + [len(lines)])]
    names = {re.search(r"Recipe: (\w+)", b[0]).group(1) for b in blocks}
    assert names == {"openai_whisper", "openai_transcribe", "asr_endpoint",
                     "azure_openai_transcribe", "mistral", "vibevoice", "funasr",
                     "mossland", "assemblyai", "tencent_asr", "openasr", "audiocpp"}
    for b in blocks:
        joined = "\n".join(b)
        for name in ("TRANSCRIPTION_API_KEY", "TRANSCRIPTION_BASE_URL", "TRANSCRIPTION_MODEL",
                     "ASR_BASE_URL", "ASR_API_KEY", "ASR_DIARIZE"):
            assert name in joined, (b[0], name)


def test_the_merge_only_supplements_are_parts_of_env_example():
    documented = _names(_read("config/env.example"))
    for path in MERGE_ONLY_SUPPLEMENTS:
        text = _read(path)
        assert "merge-only" in text.lower(), path
        assert _active(text) == {}, path
        assert _names(text) <= documented, (path, sorted(_names(text) - documented))
    assert "SSO_API_TOKENS_ENABLED=false" in _read("config/env.sso.example")
