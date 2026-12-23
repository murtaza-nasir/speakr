"""What names a recording or an account goes with it, on SQLite too, which gives
the id of a deleted row to a later one."""
import secrets
from unittest.mock import MagicMock, patch

import pytest

from src.app import app, db
from src.init_db import _remove_refs_of_deleted
from src.models import Recording, RecordingExternalRef, User
from src.models.upload_join import UploadJoinPart
from src.services.recording_deletion import delete_recording_completely
from tests.support import login_client


@pytest.fixture
def world():
    """An administrator, and an account with a recording, a reference and a waiting part."""
    s = secrets.token_hex(4)
    with app.app_context():
        admin, person = (User(username=f"{n}_{s}", email=f"{n}_{s}@local.test", password="x", is_admin=n == "rda")
                         for n in ("rda", "rdp"))
        db.session.add_all([admin, person])
        db.session.flush()
        rec = Recording(user_id=person.id, title="Budget", status="COMPLETED")
        db.session.add(rec)
        db.session.flush()
        db.session.add_all([
            RecordingExternalRef(recording_id=rec.id, user_id=person.id, system="crm", kind="case", ref="A-1"),
            UploadJoinPart(user_id=person.id, group_id=s, part_index=0, part_count=2, audio_path="local://part.wav",
                           recording_id=rec.id)])
        db.session.commit()
        ids = {"admin": admin.id, "person": person.id, "rec": rec.id}
    yield ids
    with app.app_context():
        db.session.rollback()
        for model, column in ((RecordingExternalRef, "user_id"), (UploadJoinPart, "user_id"), (Recording, "user_id"),
                              (User, "id")):
            model.query.filter(getattr(model, column).in_([ids["admin"], ids["person"]])).delete()
        db.session.commit()


def test_a_deleted_recording_takes_its_references(world):
    with app.app_context():
        delete_recording_completely(db.session.get(Recording, world["rec"]), storage=MagicMock())
        assert RecordingExternalRef.query.filter_by(recording_id=world["rec"]).count() == 0
        assert UploadJoinPart.query.filter_by(user_id=world["person"]).one().recording_id is None


def test_a_deleted_account_takes_its_references_and_waiting_parts(world):
    app.config["WTF_CSRF_ENABLED"] = False
    storage = MagicMock()
    with patch("src.services.storage.get_storage_service", return_value=storage):
        answer = login_client(app, world["admin"]).delete(f"/admin/users/{world['person']}")
    assert answer.status_code == 200
    assert "local://part.wav" in [c.args[0] for c in storage.delete.call_args_list]
    with app.app_context():
        assert RecordingExternalRef.query.filter_by(user_id=world["person"]).count() == 0
        assert UploadJoinPart.query.filter_by(user_id=world["person"]).count() == 0


@pytest.mark.skipif(not app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite"),
                    reason="PostgreSQL has no such rows")
def test_the_migration_removes_only_references_without_a_recording_or_user(world):
    with app.app_context():
        db.session.add_all([
            RecordingExternalRef(recording_id=918273, user_id=world["person"], system="crm", kind="case", ref="gone"),
            RecordingExternalRef(recording_id=world["rec"], user_id=918273, system="crm", kind="case", ref="gone")])
        db.session.commit()
        for _ in range(2):
            _remove_refs_of_deleted(db.engine, app)
            assert [r.ref for r in RecordingExternalRef.query.filter(
                (RecordingExternalRef.recording_id.in_([world["rec"], 918273]))
                | (RecordingExternalRef.user_id == 918273))] == ["A-1"]
