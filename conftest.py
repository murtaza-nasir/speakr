"""Pytest configuration for the Speakr test suite.

This file is imported by pytest BEFORE it collects any test module, so the
environment it sets here is in place before any `from src.app import app`
binds the Flask app to a database.

Goal: isolation. Point the app at a throwaway temporary SQLite database so
the test suite never reads or mutates the developer's real
`instance/transcriptions.db`. Running the suite with `pytest` therefore
needs no services and is safe on any machine / in CI.

Note: the legacy standalone invocation (`python tests/test_foo.py`) does NOT
load conftest.py, so this changes nothing for that workflow — it only affects
`pytest` runs.
"""

import os
import tempfile

# --- Isolated database (set BEFORE src.app is imported) ---------------------
# Use a real file (not :memory:) because the app and tests open multiple
# connections / app contexts, which an in-memory SQLite DB would not share.
_TEST_DIR = tempfile.mkdtemp(prefix="speakr_pytest_")
_TEST_DB_PATH = os.path.join(_TEST_DIR, "test.db")


def _worker_database_uri(base_uri):
    """Give each pytest-xdist worker a PostgreSQL database of its own.

    Every worker creates the schema and leaves rows behind, so four workers
    sharing one database would see each other's data and fail at random.
    Each worker instead uses a database named after the given one and its
    id (`speakr_suite_gw0`, ...). Like the given database, it belongs to the
    tests, so it is dropped and created empty at the start of every run;
    stale rows from an earlier run on the same server cannot reach a test.
    A run without xdist uses the given database as it is.
    """
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if not worker:
        return base_uri

    import psycopg2
    from sqlalchemy.engine import make_url

    url = make_url(base_uri)
    worker_db = f"{url.database}_{worker}"
    admin = psycopg2.connect(
        dbname="postgres",
        user=url.username,
        password=url.password,
        host=url.host or "localhost",
        port=url.port or 5432,
    )
    try:
        admin.autocommit = True
        with admin.cursor() as cursor:
            cursor.execute(f'DROP DATABASE IF EXISTS "{worker_db}"')
            cursor.execute(f'CREATE DATABASE "{worker_db}"')
    finally:
        admin.close()
    return url.set(database=worker_db).render_as_string(hide_password=False)


# PYTEST_DATABASE_URI runs the suite against another database, such as the
# PostgreSQL service of the CI job. That database must be empty and is used
# only by the tests; under pytest-xdist each worker gets a copy of its own.
_base_uri = os.environ.get("PYTEST_DATABASE_URI")
if _base_uri and _base_uri.startswith("postgresql"):
    _base_uri = _worker_database_uri(_base_uri)
os.environ["SQLALCHEMY_DATABASE_URI"] = _base_uri or f"sqlite:///{_TEST_DB_PATH}"

# The app os.makedirs(UPLOAD_FOLDER) at import time; default is /data/uploads
# which isn't writable in CI / outside Docker. Point it at the temp dir.
os.environ["UPLOAD_FOLDER"] = os.path.join(_TEST_DIR, "uploads")
# The VAPID key pair is written to CONFIG_DIR (default /data/instance) on first use
# of the push API; keep it in the temp dir too.
os.environ["CONFIG_DIR"] = os.path.join(_TEST_DIR, "config")

# --- No real external services ----------------------------------------------
# A developer's container or .env points at real services (an LLM, an
# embeddings API, an ASR server, a mail server). The suite must not call them:
# they bill, send mail, and make results depend on the host (with an
# embeddings API configured, the tests expecting embeddings to be unavailable
# fail). Every such setting is forced to what a clean CI checkout has. An
# empty value, not a removed one, because load_dotenv() never overrides a
# variable that is already set, but would fill a removed one from .env.
for _var in (
    "TEXT_MODEL_BASE_URL", "TEXT_MODEL_NAME",
    "EMBEDDING_BASE_URL", "EMBEDDING_API_KEY", "EMBEDDING_MODEL", "EMBEDDING_DIMENSIONS",
    "ASR_BASE_URL", "TRANSCRIPTION_MODEL", "TRANSCRIPTION_CONNECTOR",
    "SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD",
    "SSO_CLIENT_SECRET", "SSO_DISCOVERY_URL",
    # No directory of the host either: LDAP sign-in is off unless a test turns it on.
    "LDAP_ENABLED", "LDAP_URL", "LDAP_BIND_DN", "LDAP_BIND_PASSWORD",
):
    os.environ[_var] = ""
os.environ["USE_ASR_ENDPOINT"] = "false"
# initialize_config() hard-exits at import if no text or transcription
# service is set; these are harmless placeholders that are never reached.
os.environ["TEXT_MODEL_API_KEY"] = "test-key"
os.environ["TRANSCRIPTION_API_KEY"] = "test-key"
# No secret file of the host either: a NAME_FILE variable from a developer's .env
# names a path of the container (/run/secrets/...), and a file that is not
# there would stop the import of src.app (app_config.initialize_config).
# The names are those of SECRET_NAMES in src/utils/secret_env.py, which is not
# imported here: the src.utils package reads the environment at import.
SECRET_FILE_BASE_NAMES = (
    "ADMIN_PASSWORD", "TEXT_MODEL_API_KEY", "CHAT_MODEL_API_KEY", "TRANSLATION_MODEL_API_KEY",
    "TRANSCRIPTION_API_KEY", "ASR_API_KEY", "TENCENT_SECRET_KEY", "EMBEDDING_API_KEY",
    "SMTP_PASSWORD", "SSO_CLIENT_SECRET", "LDAP_BIND_PASSWORD", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY",
    "S3_SESSION_TOKEN", "MEETING_BOT_API_KEY", "MEETING_BOT_WEBHOOK_SECRET",
    "MS_CALENDAR_CLIENT_SECRET",
)
for _var in SECRET_FILE_BASE_NAMES:
    os.environ[_var + "_FILE"] = ""
os.environ["TRANSCRIPTION_BASE_URL"] = "https://api.openai.com/v1"

# --- Quiet, deterministic defaults for tests --------------------------------
# Only set if the caller hasn't already chosen a value.
os.environ.setdefault("SECRET_KEY", "pytest-secret-key-for-tests-only-0123456789")
os.environ.setdefault("ENABLE_AUTO_PROCESSING", "false")   # no black-hole file monitor

# Run ZERO background job-queue workers during tests. These counts are read at
# job_queue import time, so they must be set before src.app is imported. With
# workers running, enqueue() auto-starts daemon threads that claim and process
# test-created jobs in the background — racing tests that exercise the queue
# directly (e.g. test_job_queue_race_condition) and spraying FileNotFound
# errors as they try to transcribe nonexistent test files. Tests that need to
# exercise claiming drive _claim_next_job themselves.
os.environ["JOB_QUEUE_WORKERS"] = "0"
os.environ["SUMMARY_QUEUE_WORKERS"] = "0"
os.environ["INDEX_QUEUE_WORKERS"] = "0"
os.environ["CONVERT_QUEUE_WORKERS"] = "0"
# Force the agentic Inquire flag OFF for the suite: the legacy-pipeline tests
# (test_cov_inquire) patch the single-shot pipeline's internals and would
# silently route to the agent if the host .env enables the beta. The agent's
# own tests call run_inquire_agent directly and manage their env explicitly.
os.environ["ENABLE_INQUIRE_AGENT"] = "false"
# The voice-embedding canary sends a real clip to the configured transcription
# backend to check it still produces compatible embeddings. Left on, importing
# src.app in a test run POSTs audio to whatever ASR endpoint the host .env
# points at: slow, noisy in the logs, and it bills somebody for a transcription
# nobody asked for. The check has its own tests, which drive it explicitly.
os.environ["DISABLE_VOICE_EMBEDDING_CHECK"] = "true"
# The one-time rewrite of escaped transcripts (#622) would run on a thread
# beside the tests that store escaped rows on purpose, to check that search
# still finds them. Its own tests call it directly.
os.environ["DISABLE_TRANSCRIPT_UNICODE_REWRITE"] = "true"

# The webhook dispatcher thread starts with the application and posts every
# due delivery on its interval (5 seconds by default). In a test process it
# would run beside the tests that seed a due delivery and call
# run_dispatcher_pass themselves: a pass of the thread that reads the same row
# posts it for real, fails without a network and counts a failure on the
# webhook. The interval is read once when the thread starts, so a day keeps
# the thread asleep for the whole run.
os.environ["WEBHOOK_DISPATCHER_INTERVAL_SECONDS"] = "86400"
# No meeting-bot service: the tests that need one set a fake adapter, and the
# poller thread sleeps through the run, as the dispatcher above.
for _var in ("MEETING_BOT_PROVIDER", "MEETING_BOT_API_URL", "MEETING_BOT_API_KEY", "MEETING_BOT_WEBHOOK_SECRET"):
    os.environ[_var] = ""
os.environ["MEETING_BOT_POLL_INTERVAL_SECONDS"] = "86400"
# NB: do NOT force WEBHOOK_GLOBAL_ENABLED=false here — the webhook suite needs
# delivery enabled (it mocks the actual HTTP POST), so leave the default (true).

# Disable per-endpoint rate limiting under test: several auth tests POST
# /login many times from the same client IP within one run, which the real
# "10 per minute" login limit would reject with 429. Production leaves this
# enabled (default true).
os.environ.setdefault("RATELIMIT_ENABLED", "false")

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _restore_upload_folder():
    """Undo cross-test leakage of app.config['UPLOAD_FOLDER'].

    Several modules assign UPLOAD_FOLDER to a mkdtemp and remove the
    directory without restoring the previous value. This fixture snapshots
    the value before each test and restores it afterwards, so tests no
    longer depend on collection order (required for pytest-xdist).
    """
    from src.app import app

    previous = app.config.get("UPLOAD_FOLDER")
    yield
    app.config["UPLOAD_FOLDER"] = previous


@pytest.fixture(scope="session", autouse=True)
def _plain_first_session_version():
    """New accounts start at session version 0 in tests.

    In the application the first version is random (src/models/user.py), so
    that a cookie of a deleted account cannot open a new account with the same
    id. Many tests sign a user in by writing the bare id into the session,
    which is the sign-in of version 0. The random version itself is tested in
    tests/test_account_access.py, with the original function.
    """
    import src.models.user as user_module

    original = user_module._first_session_version
    user_module._first_session_version = lambda: 0
    user_module._first_session_version.original = original
    yield
    user_module._first_session_version = original


def _drop_llm_overrides():
    import sys

    llm = sys.modules.get("src.services.llm")
    if llm is not None:
        for name in llm.DYNAMIC_ATTRIBUTES:
            llm.__dict__.pop(name, None)
        llm.forget_fold_pairs()
    llm_config = sys.modules.get("src.services.llm_config")
    if llm_config is not None:
        llm_config.clear_client_cache()


@pytest.fixture(autouse=True)
def _reset_llm_module_state():
    """Give each test the live LLM configuration, not one a test left behind.

    The former constants of src.services.llm (client, TEXT_MODEL_NAME, ...)
    are computed by the module __getattr__ on every read. monkeypatch.setattr
    reads the value before patching and, on undo, sets that value as a real
    module attribute, which then shadows the live configuration for every
    later test. The names are dropped before and after each test, and the
    cached clients with them.
    """
    _drop_llm_overrides()
    yield
    _drop_llm_overrides()


_summary_job_inserted = False
_summary_listener_attached = False


def _attach_summary_job_listener():
    global _summary_listener_attached
    if _summary_listener_attached:
        return
    try:
        from sqlalchemy import event
        from src.models import ProcessingJob

        @event.listens_for(ProcessingJob, "after_insert")
        def _mark_summary_job(_mapper, _connection, target):
            global _summary_job_inserted
            if getattr(target, "job_type", None) == "summarize":
                _summary_job_inserted = True

        _summary_listener_attached = True
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _drop_left_summary_jobs():
    """Remove the summary jobs a test's transcription queued and left behind.

    A transcription queues its summary as a job of its own (D#663). Tests
    that run a transcription without workers leave that job queued in the
    shared database, where a later test that claims the next summary job
    would get it. Only waiting jobs queued by the summary hand-off during
    this test are removed, and tests that never inserted a summarize job
    skip the database roundtrip completely.
    """
    global _summary_job_inserted
    from datetime import datetime

    _attach_summary_job_listener()
    _summary_job_inserted = False
    started = datetime.utcnow()
    yield
    if _summary_listener_attached and not _summary_job_inserted:
        return
    try:
        from src.app import app, db
        from src.models import ProcessingJob

        with app.app_context():
            ProcessingJob.query.filter(
                ProcessingJob.job_type == 'summarize',
                ProcessingJob.status == 'queued',
                ProcessingJob.params.like('%after_transcription%'),
                ProcessingJob.created_at >= started,
            ).delete(synchronize_session=False)
            db.session.commit()
    except Exception:
        pass


@pytest.fixture(scope="session", autouse=True)
def _initialize_test_database():
    """Create the full schema in the throwaway DB once per session."""
    from src.app import app, bcrypt
    from src.init_db import initialize_database

    # Lower bcrypt cost in tests: the suite makes ~260 bcrypt calls per run
    # (~57 s at the default 12 rounds), and no test asserts on the cost
    # factor. Production always uses the default.
    bcrypt._log_rounds = 4
    app.config["BCRYPT_LOG_ROUNDS"] = 4

    with app.app_context():
        initialize_database(app)
        # Lower fsync cost for the throwaway test database only. Production is
        # unaffected because this lives in conftest.py. SQLite applies
        # PRAGMA synchronous per connection, so it is set on every connection
        # the test engine opens, and the connections already pooled are closed.
        from src.app import db
        if db.engine.dialect.name == 'sqlite':
            from sqlalchemy import event

            @event.listens_for(db.engine, 'connect')
            def _synchronous_off(dbapi_connection, _record):
                dbapi_connection.execute('PRAGMA synchronous=OFF')

            db.engine.dispose()

    yield

    # Audit events still queued are written before the file goes away, so the
    # writer thread does not report a missing table at the end of the run.
    try:
        from src.services import audit
        audit.flush(timeout=5)
    except Exception:
        pass

    # Best-effort cleanup of the temp DB file after the session.
    for path in (_TEST_DB_PATH, _TEST_DB_PATH + "-wal", _TEST_DB_PATH + "-shm"):
        try:
            os.remove(path)
        except OSError:
            pass
