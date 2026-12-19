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

# Per-connection SQLite tuning applied by the connect listener below. SQLite
# stores these settings per connection, so every new DBAPI connection needs
# them; WAL itself is persistent and enabled once in initialize_database().
SQLITE_CACHE_SIZE_KIB = -65536  # 64 MiB page cache limit; negative means KiB
SQLITE_SYNCHRONOUS = "NORMAL"   # safe and recommended with WAL mode
SQLITE_TEMP_STORE = "MEMORY"    # temp tables and indexes stay in memory
SQLITE_BUSY_TIMEOUT_MS = 30000  # matches the app engine connect_args timeout=30


def _casefold(value):
    return value.casefold() if isinstance(value, str) else value


@event.listens_for(Engine, "connect")
def _register_sqlite_functions(dbapi_connection, connection_record):
    """speakr_casefold(text) on SQLite connections: SQLite's LIKE folds only
    ASCII letters, so a search for "привет" would miss "Привет" (#622).
    PostgreSQL's ILIKE folds Unicode itself and needs nothing.

    Also applies per-connection SQLite tuning. PostgreSQL connections are left
    untouched. PRAGMA optimize is not per-connection tuning and runs once after
    migrations in ``optimize_sqlite_database`` instead of on every new
    connection.
    """
    if not isinstance(dbapi_connection, sqlite3.Connection):
        return
    dbapi_connection.execute(f"PRAGMA cache_size = {SQLITE_CACHE_SIZE_KIB}")
    dbapi_connection.execute(f"PRAGMA synchronous = {SQLITE_SYNCHRONOUS}")
    dbapi_connection.execute(f"PRAGMA temp_store = {SQLITE_TEMP_STORE}")
    dbapi_connection.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
    dbapi_connection.create_function("speakr_casefold", 1, _casefold, deterministic=True)


def set_sqlite_busy_timeout(engine, milliseconds):
    """Use a shorter SQLite lock wait on a specific engine.

    The process-wide connect listener above sets every SQLite connection to
    SQLITE_BUSY_TIMEOUT_MS. Engines whose best-effort writes must not wait
    that long (last-active time, audit writer) call this after create_engine();
    the engine-level listener runs after the global one and restores the
    timeout they intended through connect_args. PostgreSQL engines are ignored.
    """
    if engine.dialect.name != "sqlite":
        return

    @event.listens_for(engine, "connect")
    def _restore_busy_timeout(dbapi_connection, connection_record):
        if isinstance(dbapi_connection, sqlite3.Connection):
            dbapi_connection.execute(f"PRAGMA busy_timeout = {int(milliseconds)}")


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
