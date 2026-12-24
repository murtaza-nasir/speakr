"""The user.approved column on fresh and upgraded databases.

The migration adds the column as BOOLEAN NOT NULL DEFAULT 1, so an account
that predates it stays approved, while the model default for a new account
is False (pending) and creation sites stamp it from
REGISTRATION_REQUIRES_APPROVAL. A second startup must not touch the column
again: a pending account stays pending.

Set TEST_DATABASE_URI to a PostgreSQL URL to run the PostgreSQL test, e.g.
    TEST_DATABASE_URI=postgresql://speakr:speakr@localhost:5432/speakr
The database must be empty; the test drops every table it finds.
"""

import os
import sqlite3

import pytest
from flask import Flask
from sqlalchemy import inspect, text

from src.database import db
from src.init_db import initialize_database
import src.models  # noqa: F401  (registers the models)

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "schemas", "v0.10.10-alpha.sql")


def _app(uri):
    app = Flask(f"registration_approval_migration_{abs(hash(uri))}")
    app.config["SQLALCHEMY_DATABASE_URI"] = uri
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    db.init_app(app)
    return app


def _approved_column(engine):
    columns = {c["name"]: c for c in inspect(engine).get_columns("user")}
    return columns.get("approved")


def _sqlite_user(db_path):
    con = sqlite3.connect(db_path)
    row = con.execute('SELECT username, approved FROM "user" WHERE id = 1').fetchone()
    schema = con.execute("SELECT sql FROM sqlite_master WHERE name='user'").fetchone()
    con.close()
    return row, schema


def test_fresh_sqlite_database_has_the_approved_column(tmp_path):
    db_path = str(tmp_path / "fresh.db")
    app = _app(f"sqlite:///{db_path}")
    with app.app_context():
        initialize_database(app)
        column = _approved_column(db.engine)
        assert column is not None
        assert column["nullable"] is False
        db.session.remove()
    assert _sqlite_user(db_path)[0] is None  # no account is seeded


@pytest.fixture
def old_sqlite(tmp_path):
    db_path = str(tmp_path / "v0.10.10.db")
    with open(FIXTURE) as fh:
        schema_sql = fh.read()
    con = sqlite3.connect(db_path)
    con.executescript(schema_sql)
    assert "approved" not in {row[1] for row in con.execute('PRAGMA table_info("user")')}
    con.execute('INSERT INTO "user" (id, username, email, password) VALUES (1, ?, ?, ?)',
                ("existing", "existing@example.test", "x"))
    con.commit()
    con.close()
    return db_path


def test_sqlite_upgrade_approves_a_pre_existing_user(old_sqlite):
    app = _app(f"sqlite:///{old_sqlite}")
    with app.app_context():
        initialize_database(app)
        column = _approved_column(db.engine)
        assert column is not None
        assert column["nullable"] is False
        db.session.remove()
    # DEFAULT 1 approves the account that predates the column.
    assert _sqlite_user(old_sqlite)[0] == ("existing", 1)


def test_sqlite_second_startup_keeps_a_pending_user_pending(old_sqlite):
    app = _app(f"sqlite:///{old_sqlite}")
    with app.app_context():
        initialize_database(app)
        db.session.remove()
    con = sqlite3.connect(old_sqlite)
    con.execute('UPDATE "user" SET approved = 0 WHERE id = 1')
    con.commit()
    schema = con.execute("SELECT sql FROM sqlite_master WHERE name='user'").fetchone()
    con.close()
    with app.app_context():
        initialize_database(app)
        db.session.remove()
    # The column exists, so the migration is a no-op the second time.
    row, after_schema = _sqlite_user(old_sqlite)
    assert row == ("existing", 0)
    assert after_schema == schema


def _drop_everything(engine):
    with engine.connect() as conn:
        for table in inspect(engine).get_table_names():
            conn.execute(text(f'DROP TABLE IF EXISTS "{table}" CASCADE'))
        conn.commit()


@pytest.fixture
def shared_postgres_database():
    """One test at a time in the PostgreSQL test database.

    The suite runs in parallel in CI, and several test files empty this
    database and build it again.
    """
    import fcntl
    import tempfile
    with open(os.path.join(tempfile.gettempdir(), "speakr-test-postgres.lock"), "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URI", "").startswith("postgresql"),
                    reason="needs TEST_DATABASE_URI pointing at an empty PostgreSQL database")
def test_postgresql_upgrade_approves_a_pre_existing_user(shared_postgres_database):
    app = _app(os.environ["TEST_DATABASE_URI"])
    with app.app_context():
        engine = db.engine
        _drop_everything(engine)
        try:
            initialize_database(app)
            assert _approved_column(engine) is not None
            db.session.remove()

            # Turn it back into a database from before the column, with a user in it.
            with engine.connect() as conn:
                conn.execute(text('ALTER TABLE "user" DROP COLUMN approved'))
                conn.execute(text('INSERT INTO "user" (id, username, email, password) '
                                  "VALUES (1, 'existing', 'existing@example.test', 'x')"))
                conn.commit()

            initialize_database(app)
            with engine.connect() as conn:
                assert conn.execute(text('SELECT approved FROM "user" WHERE id = 1')).scalar() is True
                conn.execute(text('UPDATE "user" SET approved = false WHERE id = 1'))
                conn.commit()

            # A second startup does not approve the pending account again.
            initialize_database(app)
            with engine.connect() as conn:
                assert conn.execute(text('SELECT approved FROM "user" WHERE id = 1')).scalar() is False
            db.session.remove()
        finally:
            db.session.remove()
            _drop_everything(engine)
