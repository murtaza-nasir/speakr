"""World fixture and upload helpers for the external-refs API tests.

Moved verbatim out of tests/test_api_v1_external_refs.py so importing tests
no longer depend on that test module.
"""
import io
import secrets
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from src.app import app, db
from src.models import (APIToken, Folder, InternalShare, Recording, RecordingExternalRef,
                        RecordingTag, Tag, User, Webhook, WebhookDelivery)
from src.utils.token_auth import hash_token
@pytest.fixture
def world():
    with app.app_context():
        from src.models import SystemSetting
        SystemSetting.set_setting("enable_folders", "true", setting_type="boolean")
        s = secrets.token_hex(4)
        owner = User(username=f"xr_{s}", email=f"xr_{s}@local.test", password="x")
        guest = User(username=f"xrg_{s}", email=f"xrg_{s}@local.test", password="x")
        db.session.add_all([owner, guest])
        db.session.commit()
        rec = Recording(user_id=owner.id, title="Sync", status="COMPLETED", original_filename="s.wav")
        mine = Tag(name=f"mine-{s}", user_id=owner.id)
        theirs = Tag(name=f"theirs-{s}", user_id=guest.id)
        folder = Folder(name=f"f-{s}", user_id=owner.id)
        db.session.add_all([rec, mine, theirs, folder])
        db.session.commit()
        db.session.add(InternalShare(recording_id=rec.id, owner_id=owner.id, shared_with_user_id=guest.id, can_edit=True))
        tokens = {}
        for who in (owner, guest):
            p = f"tok-{secrets.token_urlsafe(16)}"
            db.session.add(APIToken(user_id=who.id, token_hash=hash_token(p), name="xr"))
            tokens[who.id] = p
        db.session.commit()
        ids = dict(owner=owner.id, guest=guest.id, rec=rec.id, mine=mine.id, theirs=theirs.id, folder=folder.id,
                   tokens=tokens)
    with patch("src.app.ENABLE_INTERNAL_SHARING", True):
        yield ids
    with app.app_context():
        db.session.rollback()
        users = [ids["owner"], ids["guest"]]
        recs = [r.id for r in Recording.query.filter(Recording.user_id.in_(users))]
        from src.services.storage import get_storage_service
        for r in Recording.query.filter(Recording.id.in_(recs)):
            if r.audio_path:
                try:
                    get_storage_service().delete(r.audio_path, missing_ok=True)
                except Exception:
                    pass
        RecordingExternalRef.query.filter(RecordingExternalRef.user_id.in_(users)).delete(synchronize_session=False)
        RecordingTag.query.filter(RecordingTag.recording_id.in_(recs)).delete(synchronize_session=False)
        InternalShare.query.filter(InternalShare.recording_id.in_(recs)).delete(synchronize_session=False)
        hooks = [w.id for w in Webhook.query.filter(Webhook.user_id.in_(users))]
        WebhookDelivery.query.filter(WebhookDelivery.webhook_id.in_(hooks)).delete(synchronize_session=False)
        Webhook.query.filter(Webhook.id.in_(hooks)).delete(synchronize_session=False)
        from src.models import ProcessingJob
        ProcessingJob.query.filter(ProcessingJob.recording_id.in_(recs)).delete(synchronize_session=False)
        Recording.query.filter(Recording.id.in_(recs)).delete(synchronize_session=False)
        Tag.query.filter(Tag.user_id.in_(users)).delete(synchronize_session=False)
        Folder.query.filter(Folder.user_id.in_(users)).delete(synchronize_session=False)
        APIToken.query.filter(APIToken.user_id.in_(users)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(users)).delete(synchronize_session=False)
        db.session.commit()


def _h(world, who="owner"):
    return {"Authorization": f"Bearer {world['tokens'][world[who]]}"}


@contextmanager
def _no_media_tools():
    def _convert(filepath, **kwargs):
        r = MagicMock()
        r.output_path = filepath
        r.was_converted = r.was_compressed = False
        r.original_codec = r.final_codec = "opus"
        r.size_reduction_percent = 0.0
        return r
    with patch("src.services.recording_ingestion.convert_if_needed", side_effect=_convert), \
            patch("src.services.recording_ingestion.get_codec_info",
                  return_value={"has_video": False, "audio_codec": "opus", "video_codec": None, "duration": 5.0}), \
            patch("src.services.recording_ingestion.get_duration", return_value=5.0), \
            patch("src.services.recording_ingestion.get_creation_date", return_value=None), \
            patch("src.services.job_queue.job_queue.enqueue", return_value=1) as enqueue:
        yield enqueue


def _upload(world, who="owner", payload=b"audio", **fields):
    data = {"file": (io.BytesIO(payload + secrets.token_bytes(8)), "memo.webm")}
    data.update(fields)
    with app.test_client() as c:
        return c.post("/api/v1/recordings/upload", data=data, headers=_h(world, who),
                      content_type="multipart/form-data")
