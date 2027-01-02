"""The user.bootstrap_admin column and its backfill migration (0031).

The column marks the administrator created from ADMIN_USERNAME and ADMIN_EMAIL
so that its protection does not depend on the mutable username and email
address. Existing accounts that match the environment are marked by the
one-shot migration. Without ADMIN_USERNAME there is nothing to mark, so the
migration stays unrecorded and a later deployment that sets the variables
still gets the backfill.
"""

import os
import sqlite3

import pytest
from flask import Flask

from src.database import db
from src.init_db import initialize_database
import src.models  # noqa: F401  (registers the models)

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "schemas", "v0.10.10-alpha.sql")


def _app(uri):
    app = Flask(f"bootstrap_admin_migration_{abs(hash(uri))}")
    app.config["SQLALCHEMY_DATABASE_URI"] = uri
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    db.init_app(app)
    return app


@pytest.fixture
def old_sqlite(tmp_path):
    db_path = str(tmp_path / "v0.10.10.db")
    with open(FIXTURE) as fh:
        schema_sql = fh.read()
    con = sqlite3.connect(db_path)
    con.executescript(schema_sql)
    assert "bootstrap_admin" not in {row[1] for row in con.execute('PRAGMA table_info("user")')}
    con.executemany(
        'INSERT INTO "user" (id, username, email, password) VALUES (?, ?, ?, ?)',
        [
            (1, "bootstrap", "ADMIN@example.test", "x"),
            (2, "other", "other@example.test", "x"),
            (3, "bootstrapx", "admin2@example.test", "x"),
        ],
    )
    con.commit()
    con.close()
    return db_path


def _flags(db_path):
    con = sqlite3.connect(db_path)
    try:
        rows = dict(con.execute('SELECT id, bootstrap_admin FROM "user"').fetchall())
        applied = con.execute(
            "SELECT COUNT(*) FROM schema_migrations WHERE migration_id = '0031_bootstrap_admin_marker'"
        ).fetchone()[0]
        return rows, applied
    finally:
        con.close()


def test_backfill_marks_only_the_matching_account(old_sqlite, monkeypatch):
    monkeypatch.setenv("ADMIN_USERNAME", " bootstrap ")
    monkeypatch.setenv("ADMIN_EMAIL", " admin@example.test ")
    app = _app(f"sqlite:///{old_sqlite}")
    with app.app_context():
        try:
            initialize_database(app)
        finally:
            db.session.remove()
    flags, applied = _flags(old_sqlite)
    assert flags == {1: 1, 2: 0, 3: 0}
    assert applied == 1


def test_backfill_is_retried_when_the_admin_environment_was_absent(old_sqlite, monkeypatch):
    monkeypatch.delenv("ADMIN_USERNAME", raising=False)
    monkeypatch.delenv("ADMIN_EMAIL", raising=False)
    app = _app(f"sqlite:///{old_sqlite}")
    with app.app_context():
        try:
            initialize_database(app)
        finally:
            db.session.remove()
    flags, applied = _flags(old_sqlite)
    assert flags == {1: 0, 2: 0, 3: 0}
    assert applied == 0

    monkeypatch.setenv("ADMIN_USERNAME", "bootstrap")
    monkeypatch.setenv("ADMIN_EMAIL", "admin@example.test")
    with app.app_context():
        try:
            initialize_database(app)
        finally:
            db.session.remove()
    flags, applied = _flags(old_sqlite)
    assert flags == {1: 1, 2: 0, 3: 0}
    assert applied == 1
