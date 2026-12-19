"""The SQLite database and its WAL are not world-readable (#506).

Also checks the SQLite connection tuning applied by the shared SQLAlchemy
connect listener and that non-SQLite engines and connections are untouched.
"""

import os
import sqlite3
import stat
import sys

import pytest
from sqlalchemy import create_engine, text

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import database as sqlite_db
from src.utils.database import remove_world_access_to_sqlite_files


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def _wal_database(path, umask=0o022):
    old = os.umask(umask)
    try:
        con = sqlite3.connect(path)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE IF NOT EXISTS t (x INTEGER)")
        con.execute("INSERT INTO t VALUES (1)")
        con.commit()
        return con
    finally:
        os.umask(old)


def test_world_bits_are_cleared_and_owner_and_group_keep_access(tmp_path):
    db = str(tmp_path / "t.db")
    con = _wal_database(db)
    try:
        paths = [db, db + "-wal", db + "-shm"]
        assert [_mode(p) for p in paths] == [0o644] * 3
        assert sorted(remove_world_access_to_sqlite_files(db)) == sorted(paths)
        assert [_mode(p) for p in paths] == [0o640] * 3
        assert remove_world_access_to_sqlite_files(db) == []
    finally:
        con.close()


def test_missing_sidecars_and_missing_database_are_fine(tmp_path):
    db = tmp_path / "plain.db"
    sqlite3.connect(db).close()
    os.chmod(db, 0o644)
    assert remove_world_access_to_sqlite_files(str(db)) == [str(db)]
    assert _mode(db) == 0o640
    assert remove_world_access_to_sqlite_files(str(tmp_path / "absent.db")) == []
    assert remove_world_access_to_sqlite_files(":memory:") == []
    assert remove_world_access_to_sqlite_files(None) == []


def test_private_modes_are_not_widened(tmp_path):
    db = tmp_path / "private.db"
    sqlite3.connect(db).close()
    os.chmod(db, 0o600)
    assert remove_world_access_to_sqlite_files(str(db)) == []
    assert _mode(db) == 0o600


def test_new_sidecars_follow_the_tightened_database(tmp_path):
    db = str(tmp_path / "t.db")
    _wal_database(db).close()
    remove_world_access_to_sqlite_files(db)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(db + suffix):
            os.remove(db + suffix)
    con = _wal_database(db)
    try:
        assert _mode(db + "-wal") == 0o640 and _mode(db + "-shm") == 0o640
    finally:
        con.close()


def _pragmas(engine):
    with engine.connect() as conn:
        return {
            "cache_size": conn.execute(text("PRAGMA cache_size")).scalar(),
            "synchronous": conn.execute(text("PRAGMA synchronous")).scalar(),
            "temp_store": conn.execute(text("PRAGMA temp_store")).scalar(),
            "busy_timeout": conn.execute(text("PRAGMA busy_timeout")).scalar(),
        }


@pytest.mark.parametrize("memory", [False, True], ids=["file", "memory"])
def test_a_fresh_sqlite_connection_gets_the_tuning_pragmas(tmp_path, memory):
    uri = "sqlite:///:memory:" if memory else f"sqlite:///{tmp_path / 'tuned.db'}"
    engine = create_engine(uri)
    try:
        assert _pragmas(engine) == {
            "cache_size": sqlite_db.SQLITE_CACHE_SIZE_KIB,
            "synchronous": 1,  # NORMAL
            "temp_store": 2,   # MEMORY
            "busy_timeout": sqlite_db.SQLITE_BUSY_TIMEOUT_MS,
        }
        with engine.connect() as conn:
            assert conn.execute(text("SELECT speakr_casefold('Привет')")).scalar() == "привет"
    finally:
        engine.dispose()


def test_an_engine_specific_busy_timeout_is_restored():
    engine = create_engine("sqlite:///:memory:")
    sqlite_db.set_sqlite_busy_timeout(engine, 250)
    try:
        pragmas = _pragmas(engine)
        assert pragmas["busy_timeout"] == 250
        assert pragmas["cache_size"] == sqlite_db.SQLITE_CACHE_SIZE_KIB
    finally:
        engine.dispose()


class _NotSqliteConnection:
    def __init__(self):
        self.calls = []

    def execute(self, *args, **kwargs):
        self.calls.append(("execute", args))

    def create_function(self, *args, **kwargs):
        self.calls.append(("create_function", args))


def test_non_sqlite_connections_are_left_untouched():
    connection = _NotSqliteConnection()
    sqlite_db._register_sqlite_functions(connection, None)
    assert connection.calls == []


class _PostgresEngine:
    class dialect:
        name = "postgresql"

    def connect(self):
        raise AssertionError("PostgreSQL engine must not be connected")


def test_sqlite_helpers_ignore_postgresql_engines():
    engine = _PostgresEngine()
    sqlite_db.set_sqlite_busy_timeout(engine, 250)
    sqlite_db.optimize_sqlite_database(engine)


def test_optimize_sqlite_database_creates_missing_planner_statistics(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'stats.db'}")
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE t (id INTEGER PRIMARY KEY, x TEXT)"))
            conn.execute(text("CREATE INDEX ix_t_x ON t(x)"))
            conn.execute(text("INSERT INTO t (x) VALUES ('a')"))
        with engine.connect() as conn:
            stat1 = conn.execute(text(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_stat1'"
            )).scalar()
        assert stat1 is None
        sqlite_db.optimize_sqlite_database(engine)
        with engine.connect() as conn:
            stat1 = conn.execute(text(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_stat1'"
            )).scalar()
        assert stat1 == 1
    finally:
        engine.dispose()
