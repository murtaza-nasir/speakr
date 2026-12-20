"""The SQLite database and its WAL are not world-readable (#506).

Also checks the two SQLite settings of src/database.py: synchronous = NORMAL
on a connection in WAL mode only, and PRAGMA optimize once at startup. Every
other setting of a connection, the busy timeout of each engine included,
stays as it was, and PostgreSQL engines and connections are untouched.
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


FULL, NORMAL = 2, 1
# What SQLite gives a connection that nobody tuned.
DEFAULT_CACHE_SIZE = -2000
DEFAULT_TEMP_STORE = 0


def _pragmas(engine):
    with engine.connect() as conn:
        return {name: conn.execute(text(f"PRAGMA {name}")).scalar()
                for name in ("journal_mode", "synchronous", "cache_size", "temp_store", "busy_timeout")}


def _make_wal(path):
    con = sqlite3.connect(path)
    try:
        assert con.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        con.execute("CREATE TABLE IF NOT EXISTS t (x)")
        con.commit()
    finally:
        con.close()


def test_a_connection_to_a_wal_database_syncs_normal(tmp_path):
    path = str(tmp_path / "wal.db")
    _make_wal(path)
    engine = create_engine(f"sqlite:///{path}")
    try:
        pragmas = _pragmas(engine)
        assert pragmas["journal_mode"] == "wal"
        assert pragmas["synchronous"] == NORMAL
        with engine.connect() as conn:
            assert conn.execute(text("SELECT speakr_casefold('Привет')")).scalar() == "привет"
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode", ["delete", "truncate", "persist"])
def test_a_connection_to_a_rollback_journal_database_keeps_full(tmp_path, mode):
    path = str(tmp_path / "journal.db")
    con = sqlite3.connect(path)
    assert con.execute(f"PRAGMA journal_mode={mode}").fetchone()[0] == mode
    con.execute("CREATE TABLE t (x)")
    con.commit()
    con.close()
    engine = create_engine(f"sqlite:///{path}")
    try:
        pragmas = _pragmas(engine)
        # delete is stored in the file; truncate and persist are per connection
        # and a new connection is back at delete. None of them is WAL.
        assert pragmas["journal_mode"] == "delete"
        assert pragmas["synchronous"] == FULL
    finally:
        engine.dispose()


def test_a_new_database_file_keeps_full(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'new.db'}")
    try:
        pragmas = _pragmas(engine)
        assert pragmas["journal_mode"] == "delete" and pragmas["synchronous"] == FULL
    finally:
        engine.dispose()


def test_an_in_memory_connection_keeps_full():
    engine = create_engine("sqlite:///:memory:")
    try:
        pragmas = _pragmas(engine)
        assert pragmas["journal_mode"] == "memory"
        assert pragmas["synchronous"] == FULL
        with engine.connect() as conn:
            assert conn.execute(text("SELECT speakr_casefold('Привет')")).scalar() == "привет"
    finally:
        engine.dispose()


def test_the_journal_mode_is_read_once_for_each_new_connection(tmp_path):
    """A connection opened before the database was put in WAL mode keeps
    FULL; the next new connection gets NORMAL. The check is not repeated on
    a pooled connection."""
    path = str(tmp_path / "late.db")
    engine = create_engine(f"sqlite:///{path}", pool_size=1, max_overflow=0)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA synchronous")).scalar() == FULL
        _make_wal(path)
        with engine.connect() as conn:   # the same pooled connection
            conn.execute(text("SELECT count(*) FROM t")).scalar()   # reads the changed file
            assert conn.execute(text("PRAGMA journal_mode")).scalar() == "wal"
            assert conn.execute(text("PRAGMA synchronous")).scalar() == FULL
        engine.dispose()
        with engine.connect() as conn:   # a new connection
            assert conn.execute(text("PRAGMA synchronous")).scalar() == NORMAL
    finally:
        engine.dispose()


def test_the_listener_runs_one_read_and_at_most_one_write(tmp_path):
    """Per new connection: PRAGMA journal_mode, and PRAGMA synchronous only
    in WAL mode. Nothing else, and never PRAGMA optimize."""
    def statements(path):
        seen = []
        con = sqlite3.connect(path)
        try:
            con.set_trace_callback(seen.append)
            sqlite_db._register_sqlite_functions(con, None)
        finally:
            con.close()
        return seen

    plain = str(tmp_path / "plain.db")
    sqlite3.connect(plain).close()
    assert statements(plain) == ["PRAGMA journal_mode"]
    wal = str(tmp_path / "wal.db")
    _make_wal(wal)
    assert statements(wal) == ["PRAGMA journal_mode", "PRAGMA synchronous = NORMAL"]


@pytest.mark.parametrize("wal", [True, False], ids=["wal", "journal"])
def test_no_other_setting_of_a_connection_is_changed(tmp_path, wal):
    """cache_size, temp_store and busy_timeout are what SQLite and the
    connect_args of the engine give: nothing global overrides them."""
    path = str(tmp_path / "plain.db")
    if wal:
        _make_wal(path)
    for timeout, expected_ms in ((None, 5000), (30, 30000), (0.25, 250)):
        connect_args = {} if timeout is None else {"timeout": timeout}
        engine = create_engine(f"sqlite:///{path}", connect_args=connect_args)
        try:
            pragmas = _pragmas(engine)
            assert pragmas["cache_size"] == DEFAULT_CACHE_SIZE
            assert pragmas["temp_store"] == DEFAULT_TEMP_STORE
            assert pragmas["busy_timeout"] == expected_ms
            assert pragmas["synchronous"] == (NORMAL if wal else FULL)
        finally:
            engine.dispose()


def test_the_tuning_helpers_that_were_left_out_do_not_exist():
    for name in ("set_sqlite_busy_timeout", "SQLITE_CACHE_SIZE_KIB", "SQLITE_TEMP_STORE",
                 "SQLITE_BUSY_TIMEOUT_MS", "SQLITE_SYNCHRONOUS"):
        assert not hasattr(sqlite_db, name), name


def test_the_three_engines_of_the_app_keep_their_own_lock_waits():
    """The app engine waits 30 s for a lock, the audit writer 5 s and the
    last-active write 0.25 s, as before. On PostgreSQL there is nothing to
    read: see test_postgresql_engines_run_no_sqlite_statement."""
    from src.app import app, db
    from src.services import audit, last_active

    with app.app_context():
        main = db.engine
        if main.dialect.name != "sqlite":
            pytest.skip("the app database is not SQLite")
        in_memory = main.url.database in (None, "", ":memory:")
        if in_memory:
            pytest.skip("the side engines of an in-memory database see another database")
        # conftest.py turns synchronous off on the engine of the test
        # database, so that setting is read on an engine made from the
        # options the app gives its own engine.
        options = app.config["SQLALCHEMY_ENGINE_OPTIONS"]
        as_app = create_engine(main.url, connect_args=options["connect_args"])
        engines = {
            "app": (main, 30000, False),
            "app options": (as_app, 30000, True),
            "audit": (audit._write_engine(main), int(audit.LOCK_WAIT_SECONDS * 1000), True),
            "last_active": (last_active._write_engine(), int(last_active.LOCK_WAIT_SECONDS * 1000), True),
        }
        assert engines["audit"][1] == 5000 and engines["last_active"][1] == 250
        mode = _pragmas(main)["journal_mode"]
        assert mode == "wal"    # initialize_database turned it on
        try:
            for name, (engine, wait_ms, production_sync) in engines.items():
                pragmas = _pragmas(engine)
                assert pragmas["busy_timeout"] == wait_ms, name
                assert pragmas["cache_size"] == DEFAULT_CACHE_SIZE, name
                assert pragmas["temp_store"] == DEFAULT_TEMP_STORE, name
                assert pragmas["journal_mode"] == mode, name
                if production_sync:
                    assert pragmas["synchronous"] == NORMAL, name
        finally:
            as_app.dispose()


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
    sqlite_db.optimize_sqlite_database(_PostgresEngine())


def test_postgresql_engines_run_no_sqlite_statement():
    """On a PostgreSQL app database: a new connection and the startup step
    send no PRAGMA. Skipped on SQLite."""
    from sqlalchemy import event

    from src.app import app, db

    with app.app_context():
        main = db.engine
        if main.dialect.name != "postgresql":
            pytest.skip("the app database is not PostgreSQL")
        seen = []

        def record(conn, cursor, statement, parameters, context, executemany):
            seen.append(statement)

        engine = create_engine(main.url)
        event.listen(engine, "before_cursor_execute", record)
        try:
            with engine.connect() as conn:
                assert conn.execute(text("SELECT 1")).scalar() == 1
            sqlite_db.optimize_sqlite_database(engine)
        finally:
            event.remove(engine, "before_cursor_execute", record)
            engine.dispose()
        assert seen and not [s for s in seen if "pragma" in s.lower()]


def _has_stat1(engine):
    with engine.connect() as conn:
        return conn.execute(text(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_stat1'"
        )).scalar()


def test_optimize_sqlite_database_creates_missing_planner_statistics(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'stats.db'}")
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE t (id INTEGER PRIMARY KEY, x TEXT)"))
            conn.execute(text("CREATE INDEX ix_t_x ON t(x)"))
            conn.execute(text("INSERT INTO t (x) VALUES ('a')"))
        assert _has_stat1(engine) is None
        # New connections alone never optimize.
        for _ in range(3):
            engine.dispose()
            assert _has_stat1(engine) is None
        sqlite_db.optimize_sqlite_database(engine)
        assert _has_stat1(engine) == 1
    finally:
        engine.dispose()


def test_initialize_database_optimizes_once_after_the_migrations():
    """The startup step calls optimize_sqlite_database once, after
    _run_migrations, and only for SQLite."""
    import inspect

    from src import init_db

    source = inspect.getsource(init_db.initialize_database)
    assert source.count("optimize_sqlite_database(engine)") == 1
    assert source.index("_run_migrations(app, engine)") < source.index("optimize_sqlite_database(engine)")
    guard = source[source.index("_run_migrations(app, engine)"):source.index("optimize_sqlite_database(engine)")]
    assert "engine.name == 'sqlite'" in guard
