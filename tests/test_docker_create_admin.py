"""The admin account from the environment is created with the example settings.

Every example configuration sets ADMIN_EMAIL=admin@example.com. example.com
publishes a null MX record, so a deliverability check rejected the address and
the container stopped at startup. The admin address is now checked for format
only; self-registration keeps the full check.
"""

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _env(work, email):
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
    env.update({
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{work}/t.db",
        "UPLOAD_FOLDER": f"{work}/uploads",
        "SECRET_KEY": "admin-test-secret-key-for-tests-0123",
        "TEXT_MODEL_API_KEY": "test-key",
        "TRANSCRIPTION_API_KEY": "test-key",
        "TRANSCRIPTION_BASE_URL": "https://api.openai.com/v1",
        "DISABLE_VOICE_EMBEDDING_CHECK": "true",
        "ENABLE_AUTO_PROCESSING": "false",
        "ADMIN_USERNAME": "admin",
        "ADMIN_EMAIL": email,
        "ADMIN_PASSWORD": "changeme-please",
    })
    return env


@pytest.fixture(scope="module")
def empty_database():
    """A database with the tables of the app and no account, created once.

    Creating it starts the app in a process of its own, so each test runs the
    script on a copy of this file.
    """
    work = tempfile.mkdtemp(prefix="speakr-admin-schema-")
    try:
        subprocess.run([sys.executable, "-c", "from src.app import app, db; app.app_context().push(); db.create_all()"],
                       cwd=ROOT, env=_env(work, "admin@example.com"), check=True, capture_output=True, timeout=300)
        yield f"{work}/t.db"
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _run(empty_database, email, query=None):
    work = tempfile.mkdtemp(prefix="speakr-admin-")
    try:
        shutil.copy(empty_database, f"{work}/t.db")
        done = subprocess.run([sys.executable, "scripts/docker_create_admin.py"], cwd=ROOT, env=_env(work, email),
                              capture_output=True, text=True, timeout=300)
        if query is None:
            return done
        con = sqlite3.connect(f"{work}/t.db")
        try:
            return done, con.execute(query).fetchone()
        finally:
            con.close()
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_the_example_admin_address_is_accepted(empty_database):
    done = _run(empty_database, "admin@example.com")
    assert done.returncode == 0, done.stdout[-800:] + done.stderr[-800:]


def test_a_malformed_admin_address_is_still_rejected(empty_database):
    done = _run(empty_database, "not-an-address")
    assert done.returncode == 1
    assert "Invalid email" in done.stdout


def test_the_created_admin_is_marked_as_bootstrap_administrator(empty_database):
    done, row = _run(empty_database, "admin@example.com",
                     "SELECT is_admin, bootstrap_admin FROM user WHERE username = 'admin'")
    assert done.returncode == 0, done.stdout[-800:] + done.stderr[-800:]
    assert row == (1, 1)
