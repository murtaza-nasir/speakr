#!/usr/bin/env python3
"""
Coverage tests for src/services/retention.py.

This module performs data-destructive auto-deletion of recordings/audio by
retention policy, so correctness matters. All external side effects (storage
byte deletion, speaker cleanup) are mocked so tests are hermetic and offline.

Strategy:
- Create User/Recording/Tag rows directly via models.
- Patch module-level policy constants (ENABLE_AUTO_DELETION, GLOBAL_RETENTION_DAYS,
  DELETION_MODE) since retention.py reads them as module globals.
- Patch retention.get_storage_service so no real disk/storage I/O happens, and
  assert the deleter is called with the correct locator.
"""

import os
import sys
import uuid
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import User, Recording, Tag, RecordingTag
from src.services import retention


def _make_storage_mock(exists=True):
    """Build a fake storage service whose .exists()/.delete() are observable."""
    storage = MagicMock()
    storage.exists.return_value = exists
    return storage


def _wipe_recordings():
    """Delete every recording and every row that refers to one.

    A bulk delete skips the ORM cascades, and PostgreSQL refuses to delete a
    recording while rows in other tables (events, shares, chunks...) still
    refer to it, so those tables are emptied first, children before parents.
    """
    tables = {"recording"}
    while True:
        more = {
            t.name for t in db.metadata.sorted_tables
            if t.name not in tables
            and any(fk.column.table.name in tables for fk in t.foreign_keys)
        }
        if not more:
            break
        tables |= more
    for table in reversed(db.metadata.sorted_tables):
        if table.name in tables:
            db.session.execute(table.delete())


class RetentionTestBase(unittest.TestCase):
    def setUp(self):
        self.ctx = app.app_context()
        self.ctx.push()
        suffix = uuid.uuid4().hex[:8]
        self.user = User(
            username=f"ret_{suffix}",
            email=f"ret_{suffix}@local.test",
            password="fakehash",
        )
        db.session.add(self.user)
        db.session.commit()
        # process_auto_deletion() operates on ALL recordings globally, and the
        # pytest session DB is shared across test files. Wipe any recordings
        # left behind by other suites so this class's global stat-counter
        # assertions are deterministic regardless of run order.
        _wipe_recordings()
        db.session.commit()
        self._created_recordings = []
        self._created_tags = []

    def tearDown(self):
        db.session.rollback()
        # Remove any recordings still present (full-delete tests may already remove them)
        for rec in self._created_recordings:
            obj = db.session.get(Recording, rec) if isinstance(rec, int) else rec
            if obj is not None and db.session.get(Recording, obj.id) is not None:
                RecordingTag.query.filter_by(recording_id=obj.id).delete()
                db.session.delete(obj)
        for tag in self._created_tags:
            obj = db.session.get(Tag, tag.id)
            if obj is not None:
                db.session.delete(obj)
        db.session.commit()
        db.session.delete(self.user)
        db.session.commit()
        self.ctx.pop()

    def make_recording(self, age_days=100, status='COMPLETED', audio_path='user/a.mp3',
                       deletion_exempt=False, audio_deleted_at=None):
        rec = Recording(
            user_id=self.user.id,
            title="rec",
            status=status,
            audio_path=audio_path,
            deletion_exempt=deletion_exempt,
            audio_deleted_at=audio_deleted_at,
        )
        db.session.add(rec)
        db.session.flush()
        # created_at has a default, so override after flush to set the age
        rec.created_at = datetime.utcnow() - timedelta(days=age_days)
        db.session.commit()
        self._created_recordings.append(rec)
        return rec

    def make_tag(self, retention_days=None, protect_from_deletion=False):
        tag = Tag(
            name=f"tag_{uuid.uuid4().hex[:8]}",
            user_id=self.user.id,
            retention_days=retention_days,
            protect_from_deletion=protect_from_deletion,
        )
        db.session.add(tag)
        db.session.flush()
        self._created_tags.append(tag)
        return tag

    def tag_recording(self, recording, tag):
        assoc = RecordingTag(recording_id=recording.id, tag_id=tag.id, order=0)
        db.session.add(assoc)
        db.session.commit()


# ---------------------------------------------------------------------------
# is_recording_exempt_from_deletion
# ---------------------------------------------------------------------------

class TestExemption(RetentionTestBase):
    def test_manual_deletion_exempt_flag(self):
        rec = self.make_recording(deletion_exempt=True)
        self.assertTrue(retention.is_recording_exempt_from_deletion(rec))

    def test_protect_from_deletion_tag(self):
        rec = self.make_recording()
        tag = self.make_tag(protect_from_deletion=True)
        self.tag_recording(rec, tag)
        self.assertTrue(retention.is_recording_exempt_from_deletion(rec))

    def test_retention_days_minus_one_is_protected(self):
        rec = self.make_recording()
        tag = self.make_tag(retention_days=-1)
        self.tag_recording(rec, tag)
        self.assertTrue(retention.is_recording_exempt_from_deletion(rec))

    def test_not_exempt_by_default(self):
        rec = self.make_recording()
        self.assertFalse(retention.is_recording_exempt_from_deletion(rec))


# ---------------------------------------------------------------------------
# get_retention_days_for_recording
# ---------------------------------------------------------------------------

class TestRetentionDays(RetentionTestBase):
    def test_no_tags_no_global_returns_none(self):
        rec = self.make_recording()
        with patch.object(retention, 'GLOBAL_RETENTION_DAYS', 0):
            self.assertIsNone(retention.get_retention_days_for_recording(rec))

    def test_global_retention_used_when_no_tags(self):
        rec = self.make_recording()
        with patch.object(retention, 'GLOBAL_RETENTION_DAYS', 30):
            self.assertEqual(retention.get_retention_days_for_recording(rec), 30)

    def test_tag_retention_overrides_global(self):
        rec = self.make_recording()
        tag = self.make_tag(retention_days=7)
        self.tag_recording(rec, tag)
        with patch.object(retention, 'GLOBAL_RETENTION_DAYS', 30):
            self.assertEqual(retention.get_retention_days_for_recording(rec), 7)

    def test_shortest_tag_retention_wins(self):
        rec = self.make_recording()
        t1 = self.make_tag(retention_days=20)
        t2 = self.make_tag(retention_days=5)
        self.tag_recording(rec, t1)
        self.tag_recording(rec, t2)
        with patch.object(retention, 'GLOBAL_RETENTION_DAYS', 30):
            self.assertEqual(retention.get_retention_days_for_recording(rec), 5)

    def test_minus_one_tag_ignored_falls_to_global(self):
        # retention_days == -1 is skipped here (handled by exemption), so global applies
        rec = self.make_recording()
        tag = self.make_tag(retention_days=-1)
        self.tag_recording(rec, tag)
        with patch.object(retention, 'GLOBAL_RETENTION_DAYS', 30):
            self.assertEqual(retention.get_retention_days_for_recording(rec), 30)


# ---------------------------------------------------------------------------
# process_auto_deletion
# ---------------------------------------------------------------------------

class TestProcessAutoDeletion(RetentionTestBase):
    def _run(self, enabled=True, global_days=30, mode='full_recording', storage=None):
        if storage is None:
            storage = _make_storage_mock(exists=True)
        with patch.object(retention, 'ENABLE_AUTO_DELETION', enabled), \
             patch.object(retention, 'GLOBAL_RETENTION_DAYS', global_days), \
             patch.object(retention, 'DELETION_MODE', mode), \
             patch.object(retention, 'get_storage_service', return_value=storage), \
             patch('src.services.speaker_cleanup.cleanup_orphaned_speakers',
                   return_value={'speakers_deleted': 0, 'embeddings_removed': 0,
                                 'speakers_evaluated': 0}):
            stats = retention.process_auto_deletion()
        return stats, storage

    def test_disabled_returns_error(self):
        stats, _ = self._run(enabled=False)
        self.assertEqual(stats, {'error': 'Auto-deletion is not enabled', 'code': 'auto_deletion_disabled'})

    def test_full_delete_removes_old_recording_and_audio(self):
        rec = self.make_recording(age_days=100, audio_path='user/old.mp3')
        rec_id = rec.id
        stats, storage = self._run(mode='full_recording', global_days=30)
        self.assertEqual(stats['deleted_full'], 1)
        # Row is gone
        self.assertIsNone(db.session.get(Recording, rec_id))
        # Audio bytes deletion invoked with the right locator
        storage.delete.assert_called_with('user/old.mp3', missing_ok=True)

    def test_recording_within_retention_kept(self):
        rec = self.make_recording(age_days=5, audio_path='user/new.mp3')
        rec_id = rec.id
        stats, storage = self._run(mode='full_recording', global_days=30)
        self.assertEqual(stats['deleted_full'], 0)
        self.assertIsNotNone(db.session.get(Recording, rec_id))
        storage.delete.assert_not_called()

    def test_exempt_recording_skipped(self):
        rec = self.make_recording(age_days=100, deletion_exempt=True)
        rec_id = rec.id
        stats, storage = self._run(mode='full_recording', global_days=30)
        self.assertEqual(stats['exempted'], 1)
        self.assertEqual(stats['deleted_full'], 0)
        self.assertIsNotNone(db.session.get(Recording, rec_id))
        storage.delete.assert_not_called()

    def test_no_retention_policy_skips_recording(self):
        rec = self.make_recording(age_days=100)
        rec_id = rec.id
        # global_days=0 and no tag retention => no policy applies
        stats, storage = self._run(mode='full_recording', global_days=0)
        self.assertEqual(stats['skipped_no_retention'], 1)
        self.assertEqual(stats['deleted_full'], 0)
        self.assertIsNotNone(db.session.get(Recording, rec_id))

    def test_audio_only_mode_deletes_audio_keeps_row(self):
        rec = self.make_recording(age_days=100, audio_path='user/keep.mp3')
        rec_id = rec.id
        stats, storage = self._run(mode='audio_only', global_days=30)
        self.assertEqual(stats['deleted_audio_only'], 1)
        # Row preserved
        row = db.session.get(Recording, rec_id)
        self.assertIsNotNone(row)
        # Audio marked deleted and bytes removed
        self.assertIsNotNone(row.audio_deleted_at)
        storage.delete.assert_called_with('user/keep.mp3', missing_ok=True)

    def test_audio_only_skips_already_deleted_audio(self):
        # In audio_only mode the query filters out audio_deleted_at != None,
        # so this recording is not even checked.
        rec = self.make_recording(
            age_days=100, audio_path='user/gone.mp3',
            audio_deleted_at=datetime.utcnow(),
        )
        stats, storage = self._run(mode='audio_only', global_days=30)
        self.assertEqual(stats['checked'], 0)
        self.assertEqual(stats['deleted_audio_only'], 0)
        storage.delete.assert_not_called()

    def test_audio_only_missing_file_marks_timestamp_without_delete(self):
        rec = self.make_recording(age_days=100, audio_path='user/missing.mp3')
        rec_id = rec.id
        storage = _make_storage_mock(exists=False)  # storage.exists -> False
        stats, storage = self._run(mode='audio_only', global_days=30, storage=storage)
        # Falls into the "already deleted or doesn't exist" branch
        self.assertEqual(stats['deleted_audio_only'], 0)
        row = db.session.get(Recording, rec_id)
        self.assertIsNotNone(row.audio_deleted_at)
        storage.delete.assert_not_called()

    def test_full_mode_completes_prior_audio_only_deletion(self):
        # Recording whose audio was already deleted (audio_only earlier);
        # full mode should still remove the row.
        rec = self.make_recording(
            age_days=100, audio_path='user/x.mp3',
            audio_deleted_at=datetime.utcnow(),
        )
        rec_id = rec.id
        stats, storage = self._run(mode='full_recording', global_days=30)
        self.assertEqual(stats['deleted_full'], 1)
        self.assertIsNone(db.session.get(Recording, rec_id))

    def test_no_eligible_recordings_is_noop(self):
        # Only a young recording exists; nothing deleted.
        rec = self.make_recording(age_days=1, audio_path='user/young.mp3')
        rec_id = rec.id
        stats, storage = self._run(mode='full_recording', global_days=30)
        self.assertEqual(stats['deleted_full'], 0)
        self.assertEqual(stats['deleted_audio_only'], 0)
        self.assertIsNotNone(db.session.get(Recording, rec_id))
        storage.delete.assert_not_called()

    def test_tag_retention_drives_deletion_over_global(self):
        # Global says keep 365 days, but a 1-day tag forces deletion of a 100-day recording.
        rec = self.make_recording(age_days=100, audio_path='user/tagged.mp3')
        rec_id = rec.id
        tag = self.make_tag(retention_days=1)
        self.tag_recording(rec, tag)
        stats, storage = self._run(mode='full_recording', global_days=365)
        self.assertEqual(stats['deleted_full'], 1)
        self.assertIsNone(db.session.get(Recording, rec_id))

    def test_failed_recording_full_deleted_past_retention(self):
        # Issue #328: FAILED recordings must be swept by retention too.
        rec = self.make_recording(age_days=100, status='FAILED', audio_path='user/failed.mp3')
        rec_id = rec.id
        stats, storage = self._run(mode='full_recording', global_days=30)
        self.assertEqual(stats['deleted_full'], 1)
        self.assertIsNone(db.session.get(Recording, rec_id))
        storage.delete.assert_called_with('user/failed.mp3', missing_ok=True)

    def test_failed_recording_audio_only_deletes_audio(self):
        rec = self.make_recording(age_days=100, status='FAILED', audio_path='user/failed2.mp3')
        rec_id = rec.id
        stats, storage = self._run(mode='audio_only', global_days=30)
        self.assertEqual(stats['deleted_audio_only'], 1)
        row = db.session.get(Recording, rec_id)
        self.assertIsNotNone(row)  # row kept in audio_only mode
        self.assertIsNotNone(row.audio_deleted_at)
        storage.delete.assert_called_with('user/failed2.mp3', missing_ok=True)

    def test_in_flight_statuses_never_swept(self):
        # QUEUED/PROCESSING recordings must never be touched, however old.
        q = self.make_recording(age_days=100, status='QUEUED', audio_path='user/q.mp3')
        p = self.make_recording(age_days=100, status='PROCESSING', audio_path='user/p.mp3')
        stats, storage = self._run(mode='full_recording', global_days=30)
        self.assertEqual(stats['checked'], 0)
        self.assertEqual(stats['deleted_full'], 0)
        self.assertIsNotNone(db.session.get(Recording, q.id))
        self.assertIsNotNone(db.session.get(Recording, p.id))
        storage.delete.assert_not_called()

    def test_failed_recording_within_retention_kept(self):
        rec = self.make_recording(age_days=5, status='FAILED', audio_path='user/fresh.mp3')
        rec_id = rec.id
        stats, storage = self._run(mode='full_recording', global_days=30)
        self.assertEqual(stats['deleted_full'], 0)
        self.assertIsNotNone(db.session.get(Recording, rec_id))
        storage.delete.assert_not_called()

    def test_error_during_deletion_increments_errors_and_rolls_back(self):
        rec = self.make_recording(age_days=100, audio_path='user/boom.mp3')
        rec_id = rec.id
        storage = _make_storage_mock(exists=True)
        storage.delete.side_effect = RuntimeError("storage down")
        stats, storage = self._run(mode='full_recording', global_days=30, storage=storage)
        self.assertEqual(stats['errors'], 1)
        self.assertEqual(stats['deleted_full'], 0)
        # Recording survives because the transaction was rolled back
        self.assertIsNotNone(db.session.get(Recording, rec_id))


# ---------------------------------------------------------------------------
# process_auto_deletion: the GLOBAL_RETENTION_DAYS > 0 / has_global_retention
# flag (retention.py lines 94 & 97).
#
# `has_global_retention = GLOBAL_RETENTION_DAYS > 0` and the subsequent
# `if not has_global_retention:` only gate an informational log line. They have
# no other behavioral effect (actual deletion eligibility is computed per
# recording by get_retention_days_for_recording). So killing mutations to these
# lines requires asserting on whether the "No global retention configured" log
# message is emitted, in addition to pinning the > 0 boundary behaviorally.
# ---------------------------------------------------------------------------

class TestGlobalRetentionFlag(RetentionTestBase):
    NO_GLOBAL_MSG = "No global retention configured"

    def _run_capturing_logs(self, global_days, mode='full_recording', storage=None):
        if storage is None:
            storage = _make_storage_mock(exists=True)
        with patch.object(retention, 'ENABLE_AUTO_DELETION', True), \
             patch.object(retention, 'GLOBAL_RETENTION_DAYS', global_days), \
             patch.object(retention, 'DELETION_MODE', mode), \
             patch.object(retention, 'get_storage_service', return_value=storage), \
             patch('src.services.speaker_cleanup.cleanup_orphaned_speakers',
                   return_value={'speakers_deleted': 0, 'embeddings_removed': 0,
                                 'speakers_evaluated': 0}), \
             patch.object(app.logger, 'info') as mock_info:
            stats = retention.process_auto_deletion()
        logged_no_global = any(
            c.args and self.NO_GLOBAL_MSG in str(c.args[0])
            for c in mock_info.call_args_list
        )
        return stats, storage, logged_no_global

    def test_global_days_zero_is_no_policy_old_recording_kept_and_logs_no_global(self):
        # Boundary: GLOBAL_RETENTION_DAYS == 0 means "no global policy", NOT
        # "delete everything older than 0 days". An old, untagged recording must
        # survive, and the "No global retention configured" branch must run.
        rec = self.make_recording(age_days=100, audio_path='user/zero.mp3')
        rec_id = rec.id
        stats, storage, logged_no_global = self._run_capturing_logs(global_days=0)
        # Behavioral: no policy => skipped, nothing deleted, row + bytes intact.
        self.assertEqual(stats['skipped_no_retention'], 1)
        self.assertEqual(stats['deleted_full'], 0)
        self.assertIsNotNone(db.session.get(Recording, rec_id))
        storage.delete.assert_not_called()
        # has_global_retention must be False at GLOBAL==0, so the
        # `if not has_global_retention:` log fires. Inverting line 97 suppresses
        # this log, breaking the assertion.
        self.assertTrue(
            logged_no_global,
            "Expected 'No global retention configured' log when GLOBAL_RETENTION_DAYS == 0",
        )

    def test_global_days_positive_makes_old_recording_eligible_and_no_global_log(self):
        # GLOBAL_RETENTION_DAYS > 0 => a global policy applies. An old recording
        # is eligible and gets deleted, and the "No global retention configured"
        # branch must NOT run.
        rec = self.make_recording(age_days=100, audio_path='user/pos.mp3')
        rec_id = rec.id
        stats, storage, logged_no_global = self._run_capturing_logs(global_days=30)
        # Behavioral: global policy applies => old recording deleted.
        self.assertEqual(stats['deleted_full'], 1)
        self.assertEqual(stats['skipped_no_retention'], 0)
        self.assertIsNone(db.session.get(Recording, rec_id))
        storage.delete.assert_called_with('user/pos.mp3', missing_ok=True)
        # has_global_retention must be True at GLOBAL==30, so the no-global log
        # must NOT fire. Mutating line 94 (> 0 -> < 0) makes it False (log fires);
        # mutating line 97 (if not -> if) makes it log too. Either breaks this.
        self.assertFalse(
            logged_no_global,
            "Did not expect 'No global retention configured' log when "
            "GLOBAL_RETENTION_DAYS > 0",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)


# ---------------------------------------------------------------------------
# A personal tag binds retention only for the recording's owner (#589)
# ---------------------------------------------------------------------------

class TestForeignPersonalTag(RetentionTestBase):
    """A share recipient may attach their own personal tag to a recording they
    can view. The owner cannot see that tag, so it must not set the
    recording's retention or exempt it."""

    def setUp(self):
        super().setUp()
        suffix = uuid.uuid4().hex[:8]
        self.other = User(username=f"ret2_{suffix}", email=f"ret2_{suffix}@local.test", password="x")
        db.session.add(self.other)
        db.session.commit()

    def tearDown(self):
        db.session.rollback()
        for tag in Tag.query.filter_by(user_id=self.other.id).all():
            RecordingTag.query.filter_by(tag_id=tag.id).delete()
            db.session.delete(tag)
        db.session.commit()
        db.session.delete(db.session.get(User, self.other.id))
        db.session.commit()
        super().tearDown()

    def foreign_tag(self, **kwargs):
        tag = Tag(name=f"ftag_{uuid.uuid4().hex[:8]}", user_id=self.other.id, **kwargs)
        db.session.add(tag)
        db.session.flush()
        return tag

    def test_foreign_personal_tag_does_not_shorten_retention(self):
        rec = self.make_recording()
        self.tag_recording(rec, self.foreign_tag(retention_days=1))
        with patch.object(retention, 'GLOBAL_RETENTION_DAYS', 30):
            self.assertEqual(retention.get_retention_days_for_recording(rec), 30)

    def test_foreign_personal_tag_does_not_exempt(self):
        rec = self.make_recording()
        self.tag_recording(rec, self.foreign_tag(retention_days=-1, protect_from_deletion=True))
        self.assertFalse(rec.deletion_exempt)
        self.assertFalse(retention.is_recording_exempt_from_deletion(rec))

    def test_owner_tag_still_counts_beside_a_foreign_one(self):
        rec = self.make_recording()
        self.tag_recording(rec, self.foreign_tag(retention_days=1))
        self.tag_recording(rec, self.make_tag(retention_days=7))
        with patch.object(retention, 'GLOBAL_RETENTION_DAYS', 30):
            self.assertEqual(retention.get_retention_days_for_recording(rec), 7)

    def test_group_tag_still_counts_whoever_made_it(self):
        from src.models import Group
        group = Group(name=f"retg_{uuid.uuid4().hex[:8]}")
        db.session.add(group)
        db.session.commit()
        try:
            rec = self.make_recording()
            self.tag_recording(rec, self.foreign_tag(retention_days=3, group_id=group.id))
            with patch.object(retention, 'GLOBAL_RETENTION_DAYS', 30):
                self.assertEqual(retention.get_retention_days_for_recording(rec), 3)
            other_rec = self.make_recording()
            self.tag_recording(other_rec, self.foreign_tag(protect_from_deletion=True, group_id=group.id))
            self.assertTrue(retention.is_recording_exempt_from_deletion(other_rec))
        finally:
            db.session.rollback()
            for tag in Tag.query.filter_by(group_id=group.id).all():
                RecordingTag.query.filter_by(tag_id=tag.id).delete()
                db.session.delete(tag)
            db.session.delete(db.session.get(Group, group.id))
            db.session.commit()

    def test_foreign_tag_does_not_delete_the_recording(self):
        rec = self.make_recording(age_days=5)
        self.tag_recording(rec, self.foreign_tag(retention_days=1))
        storage = _make_storage_mock()
        with patch.object(retention, 'ENABLE_AUTO_DELETION', True), \
                patch.object(retention, 'GLOBAL_RETENTION_DAYS', 30), \
                patch.object(retention, 'DELETION_MODE', 'full_recording'), \
                patch.object(retention, 'get_storage_service', return_value=storage), \
                patch('src.services.speaker_cleanup.cleanup_orphaned_speakers',
                      return_value={'speakers_deleted': 0, 'embeddings_removed': 0, 'speakers_evaluated': 0}):
            retention.process_auto_deletion()
        self.assertIsNotNone(db.session.get(Recording, rec.id))
        storage.delete.assert_not_called()


# ---------------------------------------------------------------------------
# Folder protection: a folder with protect_from_deletion (or retention_days
# -1) exempts its recordings from auto-deletion, while folders are on and
# while they are off, since a deletion cannot be undone. A folder's other
# retention_days values are stored but not applied.
# ---------------------------------------------------------------------------

class TestFolderProtection(RetentionTestBase):
    def setUp(self):
        super().setUp()
        from src.models import SystemSetting
        self._folders_before = SystemSetting.get_setting('enable_folders', False)
        self._created_folders = []

    def tearDown(self):
        from src.models import Folder, SystemSetting
        db.session.rollback()
        for rec in self._created_recordings:
            obj = db.session.get(Recording, rec.id)
            if obj is not None:
                obj.folder_id = None
        db.session.commit()
        for folder_id in self._created_folders:
            Folder.query.filter_by(id=folder_id).delete()
        db.session.commit()
        self._folders(self._folders_before)
        super().tearDown()

    def _folders(self, on):
        from src.models import SystemSetting
        SystemSetting.set_setting('enable_folders', 'true' if on else 'false', setting_type='boolean')

    def make_folder(self, protect_from_deletion=False, retention_days=None):
        from src.models import Folder
        folder = Folder(name=f"f_{uuid.uuid4().hex[:8]}", user_id=self.user.id,
                        protect_from_deletion=protect_from_deletion, retention_days=retention_days)
        db.session.add(folder)
        db.session.commit()
        self._created_folders.append(folder.id)
        return folder

    def in_folder(self, folder, **kw):
        rec = self.make_recording(**kw)
        rec.folder_id = folder.id
        db.session.commit()
        return rec

    def test_protecting_folder_exempts_while_folders_are_on_and_off(self):
        for protect, days in ((True, None), (False, -1)):
            rec = self.in_folder(self.make_folder(protect_from_deletion=protect, retention_days=days))
            for on in (True, False):
                self._folders(on)
                self.assertTrue(retention.is_recording_exempt_from_deletion(rec), (protect, days, on))

    def test_folder_without_protection_does_not_exempt(self):
        rec = self.in_folder(self.make_folder())
        self._folders(True)
        self.assertFalse(retention.is_recording_exempt_from_deletion(rec))

    def test_folder_retention_days_are_stored_but_not_applied(self):
        rec = self.in_folder(self.make_folder(retention_days=7))
        self._folders(True)
        self.assertFalse(retention.is_recording_exempt_from_deletion(rec))
        with patch.object(retention, 'GLOBAL_RETENTION_DAYS', 30):
            self.assertEqual(retention.get_retention_days_for_recording(rec), 30)
        with patch.object(retention, 'GLOBAL_RETENTION_DAYS', 0):
            self.assertIsNone(retention.get_retention_days_for_recording(rec))

    def _run(self, mode):
        storage = _make_storage_mock(exists=True)
        with patch.object(retention, 'ENABLE_AUTO_DELETION', True), \
             patch.object(retention, 'GLOBAL_RETENTION_DAYS', 30), \
             patch.object(retention, 'DELETION_MODE', mode), \
             patch.object(retention, 'get_storage_service', return_value=storage), \
             patch('src.services.speaker_cleanup.cleanup_orphaned_speakers',
                   return_value={'speakers_deleted': 0, 'embeddings_removed': 0,
                                 'speakers_evaluated': 0}):
            return retention.process_auto_deletion(), storage

    def test_auto_deletion_keeps_a_protected_folders_recordings(self):
        for on in (True, False):
            for mode in ('full_recording', 'audio_only'):
                self._folders(on)
                kept = self.in_folder(self.make_folder(protect_from_deletion=True), age_days=100,
                                      audio_path='user/kept.mp3')
                gone = self.make_recording(age_days=100, audio_path='user/gone.mp3')
                kept_id, gone_id = kept.id, gone.id
                stats, storage = self._run(mode)
                self.assertEqual(stats['exempted'], 1, (on, mode, stats))
                db.session.expire_all()
                kept = db.session.get(Recording, kept_id)
                self.assertIsNotNone(kept)
                self.assertIsNone(kept.audio_deleted_at)
                self.assertNotIn(('user/kept.mp3',), [c.args[:1] for c in storage.delete.call_args_list])
                if mode == 'full_recording':
                    self.assertIsNone(db.session.get(Recording, gone_id))
                else:
                    self.assertIsNotNone(db.session.get(Recording, gone_id).audio_deleted_at)
                _wipe_recordings()
                db.session.commit()
                self._created_recordings = []

    def test_admin_stats_count_a_protected_folders_recordings_as_exempted(self):
        import src.api.admin as admin_module
        admin = User(username=f"reta_{uuid.uuid4().hex[:8]}", email=f"reta_{uuid.uuid4().hex[:8]}@local.test",
                     password="x", is_admin=True)
        db.session.add(admin)
        db.session.commit()
        try:
            self.in_folder(self.make_folder(protect_from_deletion=True), age_days=100)
            self.make_recording(age_days=100)
            client = app.test_client()
            with client.session_transaction() as sess:
                sess['_user_id'] = str(admin.id)
                sess['_fresh'] = True
            for on in (True, False):
                self._folders(on)
                with patch.object(admin_module, 'ENABLE_AUTO_DELETION', True), \
                     patch.object(admin_module, 'GLOBAL_RETENTION_DAYS', 30), \
                     patch.object(retention, 'GLOBAL_RETENTION_DAYS', 30):
                    stats = client.get('/admin/auto-deletion/stats').get_json()
                self.assertEqual((stats['exempted_count'], stats['eligible_count']), (1, 1), (on, stats))
        finally:
            db.session.rollback()
            db.session.delete(db.session.get(User, admin.id))
            db.session.commit()
