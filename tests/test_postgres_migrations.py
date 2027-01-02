"""
Integration test for database migrations against a real database engine.

Runs initialize_database() and verifies that all tables and critical columns
are created successfully. Works with both SQLite (default, for local runs)
and PostgreSQL (when TEST_DATABASE_URI env var is set).

IMPORTANT: This test uses TEST_DATABASE_URI (not SQLALCHEMY_DATABASE_URI) to
avoid accidentally connecting to and destroying a real application database.

Usage:
    # Local (SQLite in-memory, safe):
    python -m pytest tests/test_postgres_migrations.py

    # Against PostgreSQL (CI or explicit testing):
    TEST_DATABASE_URI=postgresql://user:pass@localhost:5432/testdb \
        python -m pytest tests/test_postgres_migrations.py
"""

import os
import sys
import unittest

# Ensure project root is on the path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from flask import Flask
from src.database import db
# Importing models registers them with SQLAlchemy so create_all() builds all tables
import src.models  # noqa: F401
from src.init_db import initialize_database


def create_test_app():
    """Create a minimal Flask app for testing database operations.

    Uses TEST_DATABASE_URI env var (NOT SQLALCHEMY_DATABASE_URI) to prevent
    accidental connection to production/dev databases.
    """
    app = Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = os.environ.get(
        'TEST_DATABASE_URI', 'sqlite://'  # in-memory SQLite by default
    )
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.config['TESTING'] = True
    db.init_app(app)
    return app


class TestDatabaseMigrations(unittest.TestCase):
    """Test that initialize_database() runs cleanly against the configured DB engine."""

    @classmethod
    def setUpClass(cls):
        # One test file at a time in this database: the suite runs in
        # parallel in CI, and other migration tests empty it too.
        import fcntl
        import tempfile
        cls._lock = open(os.path.join(tempfile.gettempdir(), "speakr-test-postgres.lock"), "w")
        fcntl.flock(cls._lock, fcntl.LOCK_EX)
        cls.app = create_test_app()
        with cls.app.app_context():
            initialize_database(cls.app)

    @classmethod
    def tearDownClass(cls):
        try:
            cls._drop_tables()
        finally:
            cls._lock.close()

    @classmethod
    def _drop_tables(cls):
        with cls.app.app_context():
            # Use raw DROP to avoid circular FK dependency errors in SQLAlchemy's
            # drop_all() (user <-> naming_template have mutual foreign keys)
            from sqlalchemy import inspect, text
            tables = inspect(db.engine).get_table_names()
            with db.engine.connect() as conn:
                if db.engine.name == 'postgresql':
                    for table in tables:
                        conn.execute(text(f'DROP TABLE IF EXISTS "{table}" CASCADE'))
                else:
                    conn.execute(text('PRAGMA foreign_keys = OFF'))
                    for table in tables:
                        conn.execute(text(f'DROP TABLE IF EXISTS "{table}"'))
                    conn.execute(text('PRAGMA foreign_keys = ON'))
                conn.commit()

    def _get_table_names(self):
        from sqlalchemy import inspect
        inspector = inspect(db.engine)
        return inspector.get_table_names()

    def _get_column_names(self, table):
        from sqlalchemy import inspect
        inspector = inspect(db.engine)
        return [col['name'] for col in inspector.get_columns(table)]

    def test_core_tables_exist(self):
        """Verify that all core tables were created."""
        with self.app.app_context():
            tables = self._get_table_names()
            expected_tables = [
                'user', 'recording', 'recording_attachment', 'transcript_chunk', 'tag',
                'folder', 'share', 'internal_share', 'system_setting',
                'speaker', 'processing_job', 'group', 'group_membership',
            ]
            for table in expected_tables:
                self.assertIn(table, tables, f"Missing table: {table}")

    def test_public_link_attachment_permission(self):
        with self.app.app_context():
            self.assertIn('share_attachments', self._get_column_names('share'))

    def test_user_migration_columns(self):
        """Verify columns added by migrations exist on the user table."""
        with self.app.app_context():
            columns = self._get_column_names('user')
            expected = [
                'id', 'username', 'email', 'password',
                'transcription_language', 'output_language', 'ui_language',
                'summary_prompt', 'extract_events', 'name', 'job_title',
                'company', 'diarize', 'sso_provider', 'sso_issuer', 'sso_subject',
                'can_share_publicly', 'monthly_token_budget',
                'monthly_transcription_budget', 'email_verified',
                'auto_speaker_labelling', 'auto_summarization',
            ]
            for col in expected:
                self.assertIn(col, columns, f"Missing user column: {col}")

    def test_recording_migration_columns(self):
        """Verify columns added by migrations exist on the recording table."""
        with self.app.app_context():
            columns = self._get_column_names('recording')
            expected = [
                'id', 'is_inbox', 'is_highlighted', 'mime_type',
                'audio_duration_seconds', 'completed_at', 'processing_time_seconds', 'error_message',
                'folder_id', 'audio_deleted_at', 'deletion_exempt',
                'speaker_embeddings',
            ]
            for col in expected:
                self.assertIn(col, columns, f"Missing recording column: {col}")

    def test_upload_range_columns_are_added_to_an_existing_database(self):
        """A database from before the upload range gets its columns at the next start (#699)."""
        from sqlalchemy import text
        added = {'recording': ('upload_trim_start', 'upload_trim_end'),
                 'upload_join_part': ('trim_start', 'trim_end')}
        with self.app.app_context():
            for table, names in added.items():
                for name in names:
                    self.assertIn(name, self._get_column_names(table))
            with db.engine.connect() as conn:
                for table, names in added.items():
                    for name in names:
                        conn.execute(text(f'ALTER TABLE "{table}" DROP COLUMN {name}'))
                conn.commit()
            for table, names in added.items():
                for name in names:
                    self.assertNotIn(name, self._get_column_names(table))
            initialize_database(self.app)
            for table, names in added.items():
                for name in names:
                    self.assertIn(name, self._get_column_names(table), f"{table}.{name}")

    def test_sso_issuer_column_is_added_to_an_existing_database(self):
        """An existing user table without sso_issuer gets it at the next start."""
        from sqlalchemy import text
        with self.app.app_context():
            self.assertIn('sso_issuer', self._get_column_names('user'))
            with db.engine.connect() as conn:
                conn.execute(text('ALTER TABLE "user" DROP COLUMN sso_issuer'))
                conn.execute(text("DELETE FROM schema_migrations "
                                  "WHERE migration_id = '0030_user_sso_issuer'"))
                conn.commit()
            self.assertNotIn('sso_issuer', self._get_column_names('user'))
            initialize_database(self.app)
            self.assertIn('sso_issuer', self._get_column_names('user'))

    def test_tag_migration_columns(self):
        """Verify columns added by migrations exist on the tag table."""
        with self.app.app_context():
            columns = self._get_column_names('tag')
            expected = [
                'id', 'protect_from_deletion', 'group_id',
                'retention_days', 'auto_share_on_apply',
                'naming_template_id', 'export_template_id',
            ]
            for col in expected:
                self.assertIn(col, columns, f"Missing tag column: {col}")

    def test_system_settings_initialized(self):
        """Verify that default system settings were created."""
        with self.app.app_context():
            from src.models import SystemSetting
            expected_keys = [
                'transcript_length_limit', 'max_file_size_mb',
                'asr_timeout_seconds', 'disable_auto_summarization',
                'enable_folders',
            ]
            for key in expected_keys:
                setting = SystemSetting.query.filter_by(key=key).first()
                self.assertIsNotNone(setting, f"Missing system setting: {key}")

    def test_env_backed_settings_have_no_value(self):
        """Settings that fall back to .env are created without a value, so
        the .env value applies until an admin saves one (#567)."""
        with self.app.app_context():
            from src.models import SystemSetting
            from src.utils.system_settings import ENV_BACKED_SETTINGS
            for key in ENV_BACKED_SETTINGS:
                setting = SystemSetting.query.filter_by(key=key).first()
                self.assertIsNotNone(setting, f"Missing system setting: {key}")
                self.assertIsNone(setting.value, f"{key} copied a value at startup")

    def test_engine_type_matches_expectation(self):
        """Sanity check: confirm we're testing against the expected engine."""
        with self.app.app_context():
            uri = self.app.config['SQLALCHEMY_DATABASE_URI']
            engine_name = db.engine.name
            if uri.startswith('postgresql'):
                self.assertEqual(engine_name, 'postgresql')
            else:
                self.assertEqual(engine_name, 'sqlite')
