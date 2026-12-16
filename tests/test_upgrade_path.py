"""Boot the current migrations against databases created by older Speakr versions.

Speakr is self-hosted, so people upgrade from whatever version they happened to
stop at, sometimes years old. Every other test in this suite runs against a
database that `db.create_all()` just built from today's models, which is the one
shape no upgrading user ever has. This module covers the gap.

The fixtures in tests/fixtures/schemas/ are real schemas, dumped from each tag's
own models by scripts/generate_schema_fixtures.py. They are checked in as plain
SQL so the tests need no old dependencies, no network and no Docker, and cannot
drift as the tooling changes.

The assertions are deliberately about what a *bad* migration takes away rather
than what a good one adds. #379 shipped a migration that did its stated job
perfectly while destroying 27 unrelated columns; a test that only checked the
intended change would have passed.
"""

import os
import sqlite3

import pytest
from flask import Flask
from sqlalchemy import inspect

from src.database import db
from src.init_db import initialize_database
from src.models import User, Recording


FIXTURE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "schemas")
FIXTURES = sorted(f for f in os.listdir(FIXTURE_DIR) if f.endswith(".sql"))

# Columns whose values must survive an upgrade. Seeded only where the fixture
# already has them, so one list covers every version.
SKIP_SEED = {"id", "username", "email", "password"}

# Some columns are validated or normalised by their own one-shot migrations, so
# a nonsense marker would legitimately be rewritten. Seed those with values a
# real installation would hold.
REALISTIC = {
    "transcription_language": "en",
    "ui_language": "en",
    "output_language": "English",
    "auto_speaker_labelling_threshold": "medium",
    "audio_player_position": "bottom",
    "filename_date_pattern": "auto",
    "speaker_count_mode": "range",
}


def _fixture_app(db_path):
    """A second Flask app bound to the fixture database.

    Flask-SQLAlchemy supports one db instance across several apps, so this runs
    the real initialize_database() against an arbitrary file without disturbing
    the suite-wide app that conftest configured.
    """
    app = Flask(f"upgrade_test_{os.path.basename(db_path)}")
    app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{db_path}"
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    db.init_app(app)
    return app


def _seed(db_path):
    """Populate the old database the way a real installation would be."""
    con = sqlite3.connect(db_path)
    columns = {row[1]: row[2].upper() for row in con.execute('PRAGMA table_info("user")')}

    con.execute(
        'INSERT INTO "user" (id, username, email, password) VALUES (1, ?, ?, ?)',
        ("existing", "existing@example.test", "bcrypt-hash-preserved"),
    )

    seeded = {}
    for name, sql_type in columns.items():
        if name in SKIP_SEED or name.endswith("_id"):
            continue
        if name in REALISTIC:
            value = REALISTIC[name]
        elif "CHAR" in sql_type or "TEXT" in sql_type:
            value = f"keep-{name}"
        elif "INT" in sql_type or "BOOL" in sql_type or "FLOAT" in sql_type:
            value = 7
        else:
            continue
        con.execute(f'UPDATE "user" SET "{name}" = ? WHERE id = 1', (value,))
        seeded[name] = value

    con.commit()
    snapshot = {
        "columns": set(columns),
        "indexes": {
            row[0] for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='user'"
            )
        },
        "seeded": seeded,
    }
    con.close()
    return snapshot


@pytest.fixture(scope="module", params=FIXTURES, ids=[f[:-4] for f in FIXTURES])
def upgraded(request, tmp_path_factory):
    """An old database, seeded, then upgraded by the current migrations.

    Each version is upgraded once for the module. The tests that take this
    fixture only read the database; test_second_startup_is_a_no_op starts it
    again and fails when a second start changes anything.
    """
    version = request.param[:-4]
    db_path = str(tmp_path_factory.mktemp("upgraded") / f"{version}.db")

    with open(os.path.join(FIXTURE_DIR, request.param)) as fh:
        schema_sql = fh.read()
    con = sqlite3.connect(db_path)
    con.executescript(schema_sql)
    con.commit()
    con.close()

    snapshot = _seed(db_path)

    app = _fixture_app(db_path)
    with app.app_context():
        initialize_database(app)

    return {"version": version, "path": db_path, "app": app, "before": snapshot}


def _live(db_path):
    con = sqlite3.connect(db_path)
    columns = [row[1] for row in con.execute('PRAGMA table_info("user")')]
    indexes = {
        row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='user'"
        )
    }
    tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.close()
    return columns, indexes, tables


def test_no_column_is_lost(upgraded):
    """The failure mode of #379: an upgrade that silently discards user settings."""
    columns, _, _ = _live(upgraded["path"])

    missing = upgraded["before"]["columns"] - set(columns)

    assert not missing, (
        f"upgrading from {upgraded['version']} destroyed {len(missing)} column(s): "
        f"{sorted(missing)}"
    )


def test_no_value_is_lost(upgraded):
    """Columns surviving as empty is the same data loss, one step later."""
    con = sqlite3.connect(upgraded["path"])
    row = con.execute('SELECT * FROM "user" WHERE id = 1').fetchone()
    names = [d[0] for d in con.execute('SELECT * FROM "user" WHERE id = 1').description]
    con.close()
    actual = dict(zip(names, row))

    changed = {
        name: (expected, actual.get(name))
        for name, expected in upgraded["before"]["seeded"].items()
        if actual.get(name) != expected
    }

    assert not changed, f"upgrading from {upgraded['version']} altered values: {changed}"
    assert actual["password"] == "bcrypt-hash-preserved"
    assert actual["username"] == "existing"


def test_no_index_is_lost(upgraded):
    _, indexes, _ = _live(upgraded["path"])

    missing = upgraded["before"]["indexes"] - indexes

    assert not missing, f"upgrading from {upgraded['version']} dropped indexes: {sorted(missing)}"


def test_schema_reaches_the_current_model(upgraded):
    """The upgrade has to actually finish, not merely avoid breaking things."""
    columns, _, _ = _live(upgraded["path"])

    expected = {column.name for column in User.__table__.columns}

    assert expected - set(columns) == set()


def test_existing_accounts_start_without_transcript_corrections(upgraded):
    with sqlite3.connect(upgraded['path']) as con:
        assert con.execute('SELECT transcription_corrections FROM "user" WHERE id = 1').fetchone() == (None,)


def test_password_ends_up_nullable(upgraded):
    """SSO and LDAP provisioning depend on this, and it is what #379 blocked."""
    with upgraded["app"].app_context():
        password = next(
            column for column in inspect(db.engine).get_columns("user")
            if column["name"] == "password"
        )

    assert password["nullable"] is True


def test_no_scratch_tables_are_left_behind(upgraded):
    _, _, tables = _live(upgraded["path"])

    leftovers = {name for name in tables if name.endswith("_new")}

    assert not leftovers, f"migration left scratch tables behind: {sorted(leftovers)}"


def test_recording_translation_columns_exist_after_upgrade(upgraded):
    """The translation feature adds two nullable columns to recording; an
    upgrade from an older schema must gain them via the column-add helper."""
    con = sqlite3.connect(upgraded["path"])
    columns = {row[1] for row in con.execute('PRAGMA table_info("recording")')}
    con.close()

    assert "transcription_translation" in columns
    assert "transcription_translation_language" in columns


def test_recording_schema_reaches_current_model(upgraded):
    """Mirror of test_no_column_is_lost for the recording table."""
    # Every column of the current model is present after the upgrade.
    live_con = sqlite3.connect(upgraded["path"])
    after_cols = {row[1] for row in live_con.execute('PRAGMA table_info("recording")')}
    live_con.close()

    expected = {column.name for column in Recording.__table__.columns}
    assert expected - after_cols == set()


def test_attachments_are_private_on_existing_public_links(tmp_path):
    path = str(tmp_path / "old-links.db")
    with sqlite3.connect(path) as con:
        with open(os.path.join(FIXTURE_DIR, "v0.10.10-alpha.sql")) as schema:
            con.executescript(schema.read())
        con.execute('INSERT INTO "user" (id, username, email, password) VALUES (1, ?, ?, ?)',
                    ('user', 'a@b.test', 'x'))
        con.execute("INSERT INTO recording (id, user_id, title, keep_audio_only) VALUES (1, 1, 'Meeting', 0)")
        con.execute("INSERT INTO share (public_id, recording_id, user_id, share_notes) VALUES ('old', 1, 1, 1)")
    app = _fixture_app(path)
    with app.app_context():
        initialize_database(app)
        initialize_database(app)
        assert inspect(db.engine).has_table('recording_attachment')
    with sqlite3.connect(path) as con:
        assert con.execute("SELECT share_notes, share_attachments FROM share WHERE public_id='old'").fetchone() == (1, 0)


def test_transcript_template_header_column_is_added(tmp_path):
    """An old transcript_template table gains the nullable header column, and
    the templates it already holds keep their values with header NULL."""
    db_path = str(tmp_path / "templates.db")
    with open(os.path.join(FIXTURE_DIR, "v0.10.10-alpha.sql")) as fh:
        schema_sql = fh.read()
    con = sqlite3.connect(db_path)
    con.executescript(schema_sql)
    assert "header" not in {row[1] for row in con.execute('PRAGMA table_info("transcript_template")')}
    con.execute('INSERT INTO "user" (id, username, email, password) VALUES (1, ?, ?, ?)',
                ("existing", "existing@example.test", "x"))
    con.execute('INSERT INTO transcript_template (id, user_id, name, template, description, is_default) '
                'VALUES (1, 1, ?, ?, ?, 1)', ("Mine", "{{speaker}}: {{text}}", "kept"))
    con.commit()
    con.close()

    app = _fixture_app(db_path)
    with app.app_context():
        initialize_database(app)

    con = sqlite3.connect(db_path)
    columns = {row[1]: row for row in con.execute('PRAGMA table_info("transcript_template")')}
    row = con.execute('SELECT name, template, description, is_default, header FROM transcript_template').fetchone()
    con.close()
    assert "header" in columns and columns["header"][3] == 0  # nullable
    assert row == ("Mine", "{{speaker}}: {{text}}", "kept", 1, None)


def test_recording_ownerless_since_column_is_added(tmp_path):
    """An old recording table gains the nullable ownerless_since column (#572);
    its rows keep their values, owned or not, and none is marked."""
    db_path = str(tmp_path / "ownerless.db")
    with open(os.path.join(FIXTURE_DIR, "v0.10.10-alpha.sql")) as fh:
        schema_sql = fh.read()
    con = sqlite3.connect(db_path)
    con.executescript(schema_sql)
    assert "ownerless_since" not in {row[1] for row in con.execute('PRAGMA table_info("recording")')}
    con.execute('INSERT INTO "user" (id, username, email, password) VALUES (1, ?, ?, ?)',
                ("existing", "existing@example.test", "x"))
    con.execute('INSERT INTO recording (id, user_id, title, transcription, summary, status, audio_path, keep_audio_only) '
                'VALUES (1, 1, ?, ?, ?, ?, ?, 0)', ("Owned", "words", "sum", "COMPLETED", "/data/uploads/a.mp3"))
    con.execute('INSERT INTO recording (id, user_id, title, transcription, summary, status, audio_path, keep_audio_only) '
                'VALUES (2, NULL, ?, ?, ?, ?, ?, 0)', ("Left", "more", "sum2", "COMPLETED", "/data/uploads/b.mp3"))
    con.commit()
    con.close()

    app = _fixture_app(db_path)
    with app.app_context():
        initialize_database(app)

    con = sqlite3.connect(db_path)
    columns = {row[1]: row for row in con.execute('PRAGMA table_info("recording")')}
    rows = con.execute('SELECT id, user_id, title, transcription, summary, status, audio_path, ownerless_since '
                       'FROM recording ORDER BY id').fetchall()
    con.close()
    assert "ownerless_since" in columns and columns["ownerless_since"][3] == 0  # nullable
    assert rows == [(1, 1, "Owned", "words", "sum", "COMPLETED", "/data/uploads/a.mp3", None),
                    (2, None, "Left", "more", "sum2", "COMPLETED", "/data/uploads/b.mp3", None)]


def test_second_startup_is_a_no_op(upgraded):
    """Migrations run about five times per container start, and on every restart."""
    before = _live(upgraded["path"])

    with upgraded["app"].app_context():
        initialize_database(upgraded["app"])
        initialize_database(upgraded["app"])

    assert _live(upgraded["path"]) == before


class TestSectionIsolation:
    """One failing migration section must not take down the sections after it.

    Before the sections existed, everything shared a single try block, so the
    first unguarded failure silently skipped every remaining migration and the
    app booted against a part-upgraded schema.
    """

    @pytest.fixture
    def old_db(self, tmp_path):
        db_path = str(tmp_path / "poisoned.db")
        with open(os.path.join(FIXTURE_DIR, "v0.5.8-alpha.sql")) as fh:
            schema_sql = fh.read()
        con = sqlite3.connect(db_path)
        con.executescript(schema_sql)
        con.execute(
            'INSERT INTO "user" (id, username, email, password) VALUES (1, ?, ?, ?)',
            ("existing", "existing@example.test", "bcrypt-hash-preserved"),
        )
        con.commit()
        con.close()
        return db_path

    def test_later_sections_still_run_after_a_failure(self, old_db, monkeypatch):
        import src.init_db as init_db

        real_add = init_db.add_column_if_not_exists

        def poisoned(engine, table, column, column_type, logger=None):
            if column == "mime_type":  # first statement of its section
                raise RuntimeError("poisoned migration")
            return real_add(engine, table, column, column_type, logger=logger)

        monkeypatch.setattr(init_db, "add_column_if_not_exists", poisoned)

        app = _fixture_app(old_db)
        with app.app_context():
            initialize_database(app)

        con = sqlite3.connect(old_db)
        user_cols = [r[1] for r in con.execute('PRAGMA table_info("user")')]
        recording_cols = [r[1] for r in con.execute('PRAGMA table_info("recording")')]
        password_not_null = [
            r[3] for r in con.execute('PRAGMA table_info("user")') if r[1] == "password"
        ][0]
        con.close()

        # The section before the failure completed.
        assert password_not_null == 0
        # The poisoned section aborted: statements after the failing one were
        # skipped. (mime_type itself already exists in the v0.5.8 schema; the
        # poison fires on the call, not the column's absence.)
        assert "audio_deleted_at" not in recording_cols
        assert "prompt_variables" not in recording_cols
        # Sections after it still ran.
        assert "monthly_token_budget" in user_cols
        assert "speaker_count_mode" in user_cols
        # The failure is recorded, named, and loud.
        assert "recording, tag, speaker and processing columns" in app.config["MIGRATION_FAILED"]
        assert "poisoned migration" in app.config["MIGRATION_FAILED"]

    def test_a_failure_mid_session_does_not_poison_later_sections(self, old_db, monkeypatch):
        """A section failing with pending ORM writes must not damage the rest.

        Its open transaction holds SQLite's write lock, so later sections fail
        with "database is locked", and its half-built rows are flushed to disk
        by the next section that commits. The section handler rolls the session
        back to prevent both.
        """
        import src.init_db as init_db
        from src.database import db
        from src.models import SystemSetting

        real_index = init_db.create_index_if_not_exists
        fired = []

        def poisoned(*args, **kwargs):
            if not fired:
                fired.append(True)
                db.session.add(SystemSetting(key="poison-row", value="v"))
                db.session.flush()
                raise RuntimeError("poisoned mid-session")
            return real_index(*args, **kwargs)

        monkeypatch.setattr(init_db, "create_index_if_not_exists", poisoned)

        app = _fixture_app(old_db)
        with app.app_context():
            initialize_database(app)

        con = sqlite3.connect(old_db)
        leaked = con.execute(
            "SELECT COUNT(*) FROM system_setting WHERE key = 'poison-row'"
        ).fetchone()[0]
        recording_cols = [r[1] for r in con.execute('PRAGMA table_info("recording")')]
        con.close()

        assert leaked == 0, "the failed section's pending row was committed by a later section"
        # The section after the failure completed rather than dying on the lock.
        assert "file_hash" in recording_cols
        assert app.config["MIGRATION_FAILED"].count(";") == 0, (
            f"only one section should have failed: {app.config['MIGRATION_FAILED']}"
        )

    def test_next_clean_startup_heals_the_skipped_section(self, old_db, monkeypatch):
        import src.init_db as init_db

        real_add = init_db.add_column_if_not_exists

        def poisoned(engine, table, column, column_type, logger=None):
            if column == "mime_type":
                raise RuntimeError("poisoned migration")
            return real_add(engine, table, column, column_type, logger=logger)

        monkeypatch.setattr(init_db, "add_column_if_not_exists", poisoned)
        app = _fixture_app(old_db)
        with app.app_context():
            initialize_database(app)
        monkeypatch.setattr(init_db, "add_column_if_not_exists", real_add)

        clean_app = _fixture_app(old_db)
        with clean_app.app_context():
            initialize_database(clean_app)

        columns, _, _ = _live(old_db)
        assert {c.name for c in User.__table__.columns} - set(columns) == set()
        con = sqlite3.connect(old_db)
        assert "audio_deleted_at" in [r[1] for r in con.execute('PRAGMA table_info("recording")')]
        con.close()
        assert "MIGRATION_FAILED" not in clean_app.config


class TestIssue379:
    """The specific database state reported in #379, on a real historical schema."""

    @pytest.fixture
    def wedged(self, tmp_path):
        """v0.5.8 predates can_share_publicly, so the old migration stranded user_new here."""
        db_path = str(tmp_path / "wedged.db")
        with open(os.path.join(FIXTURE_DIR, "v0.5.8-alpha.sql")) as fh:
            schema_sql = fh.read()
        con = sqlite3.connect(db_path)
        con.executescript(schema_sql)
        con.execute(
            'INSERT INTO "user" (id, username, email, password) VALUES (1, ?, ?, ?)',
            ("existing", "existing@example.test", "bcrypt-hash-preserved"),
        )
        # Exactly what the old migration left behind: created, never populated.
        con.execute(
            "CREATE TABLE user_new (id INTEGER NOT NULL, username VARCHAR(20) NOT NULL, "
            "email VARCHAR(120) NOT NULL, password VARCHAR(60), PRIMARY KEY (id))"
        )
        con.commit()
        con.close()
        return db_path

    def test_starts_clean_from_the_wedged_state(self, wedged):
        app = _fixture_app(wedged)
        with app.app_context():
            initialize_database(app)

        columns, _, tables = _live(wedged)
        assert "user_new" not in tables
        assert {c.name for c in User.__table__.columns} - set(columns) == set()

        con = sqlite3.connect(wedged)
        assert con.execute('SELECT password FROM "user" WHERE id = 1').fetchone()[0] == (
            "bcrypt-hash-preserved"
        )
        con.close()

    def test_a_long_wedged_database_keeps_its_settings(self, tmp_path):
        """The trap in #379: unwedging the old migration is what destroys data.

        A database stuck since v0.5.8 kept collecting columns while the old
        migration failed every boot, so by v0.10.3 it holds 41 of them behind a
        password column that is still NOT NULL. The old migration would finally
        run here and rebuild the table from its frozen 17-column list.
        """
        db_path = str(tmp_path / "long_wedged.db")
        with open(os.path.join(FIXTURE_DIR, "v0.10.3-alpha.sql")) as fh:
            schema_sql = fh.read()
        con = sqlite3.connect(db_path)
        con.executescript(schema_sql)

        # Restore the NOT NULL the migration never managed to remove.
        con.execute("PRAGMA writable_schema=ON")
        user_sql = con.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='user'"
        ).fetchone()[0]
        assert "\tpassword VARCHAR(60), " in user_sql
        con.execute(
            "UPDATE sqlite_master SET sql=? WHERE type='table' AND name='user'",
            (user_sql.replace("\tpassword VARCHAR(60), ", "\tpassword VARCHAR(60) NOT NULL, "),),
        )
        con.commit()
        con.execute("PRAGMA writable_schema=OFF")
        con.close()

        snapshot = _seed(db_path)
        assert len(snapshot["columns"]) == 41

        app = _fixture_app(db_path)
        with app.app_context():
            initialize_database(app)

        columns, indexes, _ = _live(db_path)
        assert snapshot["columns"] - set(columns) == set(), "settings columns were destroyed"

        # Check the values before the indexes. A rebuild's damage is invisible at
        # the column-name level, because the add_column_if_not_exists() calls
        # further down the same function immediately put the names back, empty.
        con = sqlite3.connect(db_path)
        row = con.execute('SELECT * FROM "user" WHERE id = 1').fetchone()
        names = [d[0] for d in con.execute('SELECT * FROM "user" WHERE id = 1').description]
        con.close()
        actual = dict(zip(names, row))
        emptied = {
            name: (expected, actual.get(name))
            for name, expected in snapshot["seeded"].items()
            if actual.get(name) != expected
        }
        assert emptied == {}, f"settings were silently emptied: {emptied}"

        assert snapshot["indexes"] - indexes == set(), "indexes were destroyed"

    def test_sso_user_can_be_created_afterwards(self, wedged):
        app = _fixture_app(wedged)
        with app.app_context():
            initialize_database(app)

        con = sqlite3.connect(wedged)
        con.execute(
            'INSERT INTO "user" (username, email, password, sso_provider, sso_subject) '
            "VALUES ('sso', 'sso@example.test', NULL, 'oidc', 'subject-1')"
        )
        con.commit()
        assert con.execute(
            'SELECT COUNT(*) FROM "user" WHERE password IS NULL'
        ).fetchone()[0] == 1
        con.close()


def test_share_audit_log_rows_are_copied_to_the_audit_log(tmp_path):
    """The rows of the former share_audit_log table arrive in audit_event with
    their values (ledger id 0009), the old table keeps its rows and columns,
    and a second start copies nothing twice."""
    db_path = str(tmp_path / "shares.db")
    with open(os.path.join(FIXTURE_DIR, "v0.10.10-alpha.sql")) as fh:
        schema_sql = fh.read()
    con = sqlite3.connect(db_path)
    con.executescript(schema_sql)
    old_columns = [row[1] for row in con.execute('PRAGMA table_info("share_audit_log")')]
    for user_id, name in ((1, "owner"), (2, "reader")):
        con.execute('INSERT INTO "user" (id, username, email, password) VALUES (?, ?, ?, ?)',
                    (user_id, name, f"{name}@example.test", "x"))
    con.execute('INSERT INTO recording (id, user_id, title, status, keep_audio_only) VALUES (5, 1, ?, ?, 0)',
                ("kept", "COMPLETED"))
    con.execute('INSERT INTO share_audit_log (id, action, recording_id, actor_id, target_user_id, '
                'permissions_granted, timestamp, share_id, notes, ip_address) VALUES '
                '(1, ?, 5, 1, 2, ?, ?, NULL, ?, ?)',
                ("created", '{"can_edit": true, "can_reshare": false}', "2026-02-03 04:05:06.000000",
                 "Shared by owner", "203.0.113.9"))
    con.execute('INSERT INTO share_audit_log (id, action, recording_id, actor_id, target_user_id, '
                'timestamp, share_id, notes) VALUES (2, ?, 5, 1, 2, ?, 9, ?)',
                ("cascade_revoked", "2026-02-04 04:05:06.000000", "Cascaded from revoking user 3"))
    con.commit()
    con.close()

    app = _fixture_app(db_path)
    for _ in range(2):
        with app.app_context():
            initialize_database(app)

    con = sqlite3.connect(db_path)
    rows = con.execute(
        'SELECT event, event_group, actor_kind, actor_user_id, target_user_id, recording_id, '
        'recording_owner_id, ip, outcome, details, created_at, dedup_key FROM audit_event '
        "WHERE event LIKE 'share.internal.%' ORDER BY id").fetchall()
    kept = con.execute('SELECT id, action, notes FROM share_audit_log ORDER BY id').fetchall()
    columns_after = [row[1] for row in con.execute('PRAGMA table_info("share_audit_log")')]
    ledger = con.execute("SELECT COUNT(*) FROM schema_migrations WHERE migration_id LIKE '0009_%'").fetchone()[0]
    con.close()

    import json
    assert [row[:9] for row in rows] == [
        ("share.internal.created", "share", "session", 1, 2, 5, 1, "203.0.113.9", "success"),
        ("share.internal.revoked", "share", "session", 1, 2, 5, 1, None, "success"),
    ]
    assert [json.loads(row[9]) for row in rows] == [
        {"imported": True, "can_edit": True, "can_reshare": False},
        {"imported": True, "share_id": 9, "cascade": True},
    ]
    assert [row[10][:19] for row in rows] == ["2026-02-03 04:05:06", "2026-02-04 04:05:06"]
    assert [row[11] for row in rows] == ["share_audit_log:1", "share_audit_log:2"]
    assert not any("Shared by owner" in str(value) for row in rows for value in row)
    assert kept == [(1, "created", "Shared by owner"), (2, "cascade_revoked", "Cascaded from revoking user 3")]
    assert columns_after == old_columns
    assert ledger == 1


@pytest.mark.parametrize("fixture", ["v0.10.3-alpha.sql", "v0.10.10-alpha.sql"])
def test_ended_recording_sessions_lose_their_text_and_nothing_else(tmp_path, fixture):
    """The title and notes typed at the end of a browser recording, and the
    file name of an upload in slices, are cleared in ended sessions (ledger
    id 0010). The rows, their other values and a session in progress stay.
    v0.10.3 has no kind and no upload_filename column yet: both are added
    before the cleanup reads them."""
    db_path = str(tmp_path / "sessions.db")
    with open(os.path.join(FIXTURE_DIR, fixture)) as fh:
        schema_sql = fh.read()
    con = sqlite3.connect(db_path)
    con.executescript(schema_sql)
    has_upload = "upload_filename" in [row[1] for row in con.execute('PRAGMA table_info("recording_session")')]
    con.execute('INSERT INTO "user" (id, username, email, password) VALUES (1, ?, ?, ?)',
                ("owner", "owner@example.test", "x"))
    con.execute("INSERT INTO recording (id, user_id, title, status, keep_audio_only) VALUES (5, 1, 'kept', 'COMPLETED', 0)")
    typed = '{"title": "typed title", "notes": "typed notes"}'
    sessions = [("s-finalized", "finalized", 5), ("s-deleted", "finalized", None), ("s-expired", "expired", None),
                ("s-failed-kept", "failed", 5), ("s-failed-gone", "failed", 99), ("s-recording", "recording", None)]
    for sid, status, rec_id in sessions:
        if has_upload:
            con.execute('INSERT INTO recording_session (id, user_id, mime_type, kind, upload_filename, status, '
                        'chunk_count, bytes_received, finalized_recording_id, finalize_metadata, error_message, '
                        "created_at, last_seen_at) VALUES (?, 1, 'audio/webm', 'recorder', 'talk.mp4', ?, 3, 77, ?, "
                        "?, 'kept error', '2026-02-03 04:05:06.000000', '2026-02-03 05:05:06.000000')",
                        (sid, status, rec_id, typed))
        else:
            con.execute('INSERT INTO recording_session (id, user_id, mime_type, status, chunk_count, '
                        'bytes_received, finalized_recording_id, finalize_metadata, error_message, created_at, '
                        "last_seen_at) VALUES (?, 1, 'audio/webm', ?, 3, 77, ?, ?, 'kept error', "
                        "'2026-02-03 04:05:06.000000', '2026-02-03 05:05:06.000000')", (sid, status, rec_id, typed))
    con.commit()
    con.close()

    app = _fixture_app(db_path)
    for _ in range(2):
        with app.app_context():
            initialize_database(app)

    con = sqlite3.connect(db_path)
    rows = {row[0]: row[1:] for row in con.execute(
        'SELECT id, finalize_metadata, upload_filename, status, chunk_count, bytes_received, error_message, '
        'created_at, mime_type, kind FROM recording_session')}
    ledger = con.execute("SELECT COUNT(*) FROM schema_migrations WHERE migration_id LIKE '0010_%'").fetchone()[0]
    recording = con.execute("SELECT title, status FROM recording WHERE id = 5").fetchone()
    con.close()

    assert ledger == 1
    assert recording == ("kept", "COMPLETED")
    assert set(rows) == {sid for sid, _status, _rec in sessions}
    name = "talk.mp4" if has_upload else None
    kept = {"s-failed-kept": (typed, name), "s-recording": (typed, name)}
    for sid, status, _rec in sessions:
        assert rows[sid][:2] == kept.get(sid, (None, None)), sid
        assert rows[sid][2:8] == (status, 3, 77, "kept error", "2026-02-03 04:05:06.000000", "audio/webm"), sid
        assert rows[sid][8] == "recorder", sid
