"""
Database initialization module.

This module creates and exports the SQLAlchemy database instance
that is used across all models.
"""

import sqlite3

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event, text
from sqlalchemy.engine import Engine

# Create the SQLAlchemy database instance
# This will be initialized with the Flask app using db.init_app(app)
db = SQLAlchemy()


def _casefold(value):
    return value.casefold() if isinstance(value, str) else value


def _lower(value):
    return value.lower() if isinstance(value, str) else value


def _sync_normal_in_wal(dbapi_connection):
    """PRAGMA synchronous = NORMAL on a connection whose database is in WAL
    mode; any other connection keeps its setting (FULL by default).

    In WAL mode NORMAL syncs the WAL at a checkpoint and not at every commit.
    The database stays consistent after a power loss or a crash of the host,
    but the last commits before it can be missing. With a rollback journal
    NORMAL has a small chance of corruption in that case, so it is never set
    there, nor on an in-memory database.

    The setting is per connection, so this runs once for each new DBAPI
    connection (a pooled connection is new once; the side engines of the
    audit log and the last-active time open one per write), never for each
    query. It costs one PRAGMA read: 20 to 50 microseconds were measured for
    a new connection with its first query. A database that cannot be read
    here is left alone."""
    try:
        row = dbapi_connection.execute("PRAGMA journal_mode").fetchone()
        if row and str(row[0]).lower() == "wal":
            dbapi_connection.execute("PRAGMA synchronous = NORMAL")
    except sqlite3.Error:
        pass


@event.listens_for(Engine, "connect")
def _register_sqlite_functions(dbapi_connection, connection_record):
    """speakr_casefold(text) and speakr_lower(text) on SQLite connections.
    SQLite's LIKE and lower() fold only ASCII letters, so a search for
    "привет" would miss "Привет" (#622). Text search uses the case fold;
    names use lower (#837), where distinct spellings such as Weiß and Weiss
    stay separate. PostgreSQL uses its own ILIKE and lower().

    Also sets synchronous = NORMAL on a SQLite connection in WAL mode.
    No other setting of the connection is changed: the busy timeout stays
    the one each engine passes in connect_args. PostgreSQL connections are
    left untouched. PRAGMA optimize runs once after the migrations, in
    ``optimize_sqlite_database``, and not on every new connection.
    """
    if not isinstance(dbapi_connection, sqlite3.Connection):
        return
    dbapi_connection.create_function("speakr_casefold", 1, _casefold, deterministic=True)
    dbapi_connection.create_function("speakr_lower", 1, _lower, deterministic=True)
    _sync_normal_in_wal(dbapi_connection)


def optimize_sqlite_database(engine):
    """Refresh SQLite planner statistics once after startup migrations.

    PRAGMA optimize is a maintenance command, not a connection setting. On a
    new connection with tables lacking sqlite_stat1 it can run ANALYZE, so
    doing it on every pooled connect would add write work and lock contention
    to connection setup. Running it once at startup after schema changes
    follows SQLite's recommendation. PostgreSQL is left untouched.
    """
    if engine.dialect.name != "sqlite":
        return
    with engine.connect() as conn:
        conn.execute(text("PRAGMA optimize"))
        conn.commit()
