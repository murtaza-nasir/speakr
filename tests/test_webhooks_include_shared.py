"""Recipients' webhooks for shared recordings (mailr spec W6).

A webhook with include_shared receives the recording.* events of recordings
shared with its owner, with data.owner_user_id; without it, nothing.

SHARED-DB: users, shares, refs, webhooks, deliveries and the recording are removed afterwards.
"""

import json
import os
import secrets
import sys
from datetime import datetime
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import (InternalShare, Recording, RecordingExternalRef, User, Webhook, WebhookDelivery)
from src.services import webhook_dispatch as wd

app.config["WTF_CSRF_ENABLED"] = False


@pytest.fixture
def world():
    with app.app_context():
        s = secrets.token_hex(4)
        owner = User(username=f"ws_{s}", email=f"ws_{s}@local.test", password="x")
        guest = User(username=f"wsg_{s}", email=f"wsg_{s}@local.test", password="x")
        db.session.add_all([owner, guest])
        db.session.commit()
        rec = Recording(user_id=owner.id, title="Sync", status="COMPLETED", original_filename="s.wav")
        db.session.add(rec)
        db.session.commit()
        db.session.add(InternalShare(recording_id=rec.id, owner_id=owner.id, shared_with_user_id=guest.id))
        db.session.add_all([RecordingExternalRef(recording_id=rec.id, user_id=owner.id, system="mailr", kind="event", ref="owner-ref"),
                            RecordingExternalRef(recording_id=rec.id, user_id=guest.id, system="mailr", kind="event", ref="guest-ref")])
        db.session.commit()      # before the webhooks exist
        events = json.dumps(["recording.updated", "recording.summary.completed"])
        hooks = {
            "owner": Webhook(user_id=owner.id, name="o", url="https://example.com/o", secret="s" * 40, events=events),
            "guest_in": Webhook(user_id=guest.id, name="g", url="https://example.com/g", secret="s" * 40, events=events,
                                include_shared=True),
            "guest_out": Webhook(user_id=guest.id, name="g2", url="https://example.com/g2", secret="s" * 40, events=events),
        }
        db.session.add_all(hooks.values())
        db.session.commit()
        ids = dict(owner=owner.id, guest=guest.id, rec=rec.id, hooks={k: h.id for k, h in hooks.items()})
    with patch("src.app.ENABLE_INTERNAL_SHARING", True):
        yield ids
    with app.app_context():
        db.session.rollback()
        WebhookDelivery.query.filter(WebhookDelivery.webhook_id.in_(ids["hooks"].values())).delete(synchronize_session=False)
        Webhook.query.filter(Webhook.id.in_(ids["hooks"].values())).delete(synchronize_session=False)
        RecordingExternalRef.query.filter_by(recording_id=ids["rec"]).delete()
        InternalShare.query.filter_by(recording_id=ids["rec"]).delete()
        Recording.query.filter_by(id=ids["rec"]).delete()
        User.query.filter(User.id.in_([ids["owner"], ids["guest"]])).delete(synchronize_session=False)
        db.session.commit()


def _payloads(world, key):
    with app.app_context():
        return [json.loads(d.payload) for d in WebhookDelivery.query.filter_by(webhook_id=world["hooks"][key])]


def test_a_recipient_webhook_gets_shared_events_when_asked(world):
    with app.app_context():
        wd.emit_webhook_event(user_id=world["owner"], event_type="recording.summary.completed",
                              data={"recording_id": world["rec"], "title": "Sync"})
    owner = _payloads(world, "owner")
    guest = _payloads(world, "guest_in")
    assert len(owner) == 1 and "owner_user_id" not in owner[0]["data"]
    assert [r["ref"] for r in owner[0]["data"]["external_refs"]] == ["owner-ref"]
    assert len(guest) == 1 and guest[0]["data"]["owner_user_id"] == world["owner"]
    assert guest[0]["user_id"] == world["guest"]
    assert [r["ref"] for r in guest[0]["data"]["external_refs"]] == ["guest-ref"]   # each sees only their own
    assert _payloads(world, "guest_out") == []


def test_an_edit_reaches_the_recipient_too(world):
    with app.app_context():
        r = db.session.get(Recording, world["rec"])
        r.title = "Renamed"
        db.session.commit()
    assert [p["data"]["fields_changed"] for p in _payloads(world, "guest_in")] == [["title"]]


def test_no_sharing_no_recipient_events(world):
    with patch("src.app.ENABLE_INTERNAL_SHARING", False), app.app_context():
        wd.emit_webhook_event(user_id=world["owner"], event_type="recording.summary.completed",
                              data={"recording_id": world["rec"], "title": "Sync"})
    assert len(_payloads(world, "owner")) == 1 and _payloads(world, "guest_in") == []


def test_include_shared_is_set_through_the_api(world):
    from flask import g, has_app_context
    from flask.testing import FlaskClient

    class _Client(FlaskClient):
        def open(self, *args, **kwargs):
            if has_app_context():
                g.pop('_login_user', None)
            return super().open(*args, **kwargs)

    c = _Client(app, app.response_class, use_cookies=True)
    with c.session_transaction() as sess:
        sess["_user_id"] = str(world["guest"])
    resp = c.patch(f"/api/v1/webhooks/{world['hooks']['guest_out']}", json={"include_shared": True})
    assert resp.status_code == 200 and resp.get_json()["include_shared"] is True


def test_a_recipients_reference_tells_the_owner_nothing(world):
    with app.app_context():
        db.session.add(RecordingExternalRef(recording_id=world["rec"], user_id=world["guest"], system="mailr",
                                            kind="conversation", ref="guest-2"))
        db.session.commit()
    assert _payloads(world, "owner") == [] and _payloads(world, "guest_in") == []
    with app.app_context():
        db.session.add(RecordingExternalRef(recording_id=world["rec"], user_id=world["owner"], system="mailr",
                                            kind="conversation", ref="owner-2"))
        db.session.commit()
    assert [p["data"]["fields_changed"] for p in _payloads(world, "owner")] == [["external_refs"]]



@pytest.mark.parametrize("owner_hook", [False, True])
def test_title_omission_reaches_recipient_webhooks(world, owner_hook):
    """webhook_omit_titles leaves the title out of every delivery of the
    event, also when only a recipient webhook receives it (#745)."""
    with app.app_context():
        db.session.get(Webhook, world["hooks"]["owner"]).enabled = owner_hook
        db.session.commit()
        data = {"recording_id": world["rec"], "title": "Sync", "original_filename": "s.wav"}
        with patch("src.services.webhook_dispatch.omit_titles", return_value=True):
            wd.enqueue_event(db.session, world["owner"], "recording.summary.completed", data)
    assert data == {"recording_id": world["rec"], "title": "Sync", "original_filename": "s.wav"}
    (guest,) = _payloads(world, "guest_in")
    payloads = [guest] + _payloads(world, "owner")
    assert len(payloads) == (2 if owner_hook else 1)
    for payload in payloads:
        assert "title" not in payload["data"] and "original_filename" not in payload["data"]
        assert payload["data"]["recording_id"] == world["rec"]


def test_recipient_webhooks_keep_the_title_without_omission(world):
    with app.app_context():
        db.session.get(Webhook, world["hooks"]["owner"]).enabled = False
        db.session.commit()
        with patch("src.services.webhook_dispatch.omit_titles", return_value=False):
            wd.enqueue_event(db.session, world["owner"], "recording.summary.completed",
                             {"recording_id": world["rec"], "title": "Sync", "original_filename": "s.wav"})
    (guest,) = _payloads(world, "guest_in")
    assert (guest["data"]["title"], guest["data"]["original_filename"]) == ("Sync", "s.wav")


# --- the access is asked again before a delivery is sent --------------------------

@pytest.fixture
def quiet_queue():
    """Deliveries other test files left due are not part of a pass here."""
    from datetime import datetime
    with app.app_context():
        WebhookDelivery.query.filter(WebhookDelivery.status.in_(("pending", "failed"))).update(
            {"status": "success", "delivered_at": datetime(2020, 1, 1)}, synchronize_session=False)
        db.session.commit()


def _rows(world, key):
    db.session.expire_all()
    return WebhookDelivery.query.filter_by(webhook_id=world["hooks"][key]).order_by(WebhookDelivery.id).all()


def _pass(status=200):
    """One pass of the dispatcher, retries due at once. Returns the URLs that were called."""
    from datetime import datetime
    WebhookDelivery.query.filter_by(status="failed").update({"next_retry_at": datetime(2020, 1, 1)})
    db.session.commit()
    with patch.object(wd, "_post_delivery", return_value=(status, "", None)) as post:
        wd.run_dispatcher_pass()
    return [call.args[1].url for call in post.call_args_list]


def _emit(world, event="recording.summary.completed"):
    wd.emit_webhook_event(user_id=world["owner"], event_type=event,
                          data={"recording_id": world["rec"], "title": "Sync"})


def _end_share(world):
    db.session.delete(InternalShare.query.filter_by(recording_id=world["rec"]).one())
    db.session.commit()
    # The end of the share is an update of the recording of its own
    WebhookDelivery.query.filter(WebhookDelivery.webhook_id.in_(world["hooks"].values()),
                                 WebhookDelivery.event_type == "recording.updated").delete()
    db.session.commit()


def test_a_retry_after_the_share_ended_is_refused(world, quiet_queue):
    with app.app_context():
        _emit(world)
        assert sorted(_pass(503)) == ["https://example.com/g", "https://example.com/o"]
        assert [d.status for d in _rows(world, "guest_in")] == ["failed"]
        _end_share(world)
        # The owner's own delivery goes on
        assert _pass(200) == ["https://example.com/o"]
        (refused,), (sent,) = _rows(world, "guest_in"), _rows(world, "owner")
        assert (refused.status, refused.next_retry_at, refused.attempt_count) == ("refused", None, 1)
        assert "no longer shared" in refused.error_message
        assert sent.status == "success"
        hook = db.session.get(Webhook, world["hooks"]["guest_in"])
        assert (hook.enabled, hook.consecutive_failures or 0) == (True, 0)
        assert _pass(200) == []


def test_a_retry_is_sent_while_the_recording_is_shared(world, quiet_queue):
    with app.app_context():
        _emit(world)
        _pass(503)
        assert sorted(_pass(200)) == ["https://example.com/g", "https://example.com/o"]
        assert [d.status for d in _rows(world, "guest_in")] == ["success"]


def _replay(world, who, key):
    from tests.support import login_client
    row = _rows(world, key)[-1]
    url = f"/api/v1/webhooks/{row.webhook_id}/deliveries/{row.id}/replay"
    resp = login_client(app, world[who], clear="pop").post(url)
    assert resp.status_code == 202, resp.get_data(as_text=True)
    return resp.get_json()


def test_a_replay_after_the_share_ended_is_refused(world, quiet_queue):
    with app.app_context():
        _emit(world)
        _pass(200)
        assert _replay(world, "guest", "guest_in")["status"] == "pending"
        assert _pass(200) == ["https://example.com/g"]
        _end_share(world)
        body = _replay(world, "guest", "guest_in")
        assert (body["status"], body["next_retry_at"]) == ("refused", None)
        assert _replay(world, "owner", "owner")["status"] == "pending"
        assert _pass(200) == ["https://example.com/o"]


def test_the_events_of_an_own_recording_are_sent_after_its_deletion(world, quiet_queue):
    with app.app_context():
        _emit(world)
        InternalShare.query.filter_by(recording_id=world["rec"]).delete()
        RecordingExternalRef.query.filter_by(recording_id=world["rec"]).delete()
        Recording.query.filter_by(id=world["rec"]).delete()
        db.session.commit()
        assert _pass(200) == ["https://example.com/o"]
        assert [d.status for d in _rows(world, "guest_in")] == ["refused"]


# --- the account is asked again before a delivery is sent -----------------------

def _disable(world, who, monkeypatch):
    monkeypatch.setenv("LDAP_ENABLED", "true")
    db.session.get(User, world[who]).directory_disabled_at = datetime.utcnow()
    db.session.commit()


def test_a_directory_disabled_owner_does_not_get_a_queued_delivery(world, quiet_queue, monkeypatch):
    with app.app_context():
        _emit(world)
        _disable(world, "owner", monkeypatch)
        assert _pass(200) == ["https://example.com/g"]
        (refused,) = _rows(world, "owner")
        assert (refused.status, refused.next_retry_at, refused.attempt_count) == ("refused", None, 0)
        assert "directory" in refused.error_message
        hook = db.session.get(Webhook, world["hooks"]["owner"])
        assert hook.enabled is True
        assert [d.status for d in _rows(world, "guest_in")] == ["success"]
        assert _pass(200) == []


def test_a_directory_disabled_owner_does_not_get_a_failed_retry(world, quiet_queue, monkeypatch):
    with app.app_context():
        _emit(world)
        assert sorted(_pass(503)) == ["https://example.com/g", "https://example.com/o"]
        _disable(world, "owner", monkeypatch)
        assert _pass(200) == ["https://example.com/g"]
        (refused,) = _rows(world, "owner")
        assert (refused.status, refused.next_retry_at, refused.attempt_count) == ("refused", None, 1)
        assert "directory" in refused.error_message
        hook = db.session.get(Webhook, world["hooks"]["owner"])
        assert hook.enabled is True
        assert [d.status for d in _rows(world, "guest_in")] == ["success"]


def test_a_directory_disabled_recipient_does_not_get_a_shared_delivery(world, quiet_queue, monkeypatch):
    with app.app_context():
        _emit(world)
        _disable(world, "guest", monkeypatch)
        assert _pass(200) == ["https://example.com/o"]
        (refused,) = _rows(world, "guest_in")
        assert (refused.status, refused.next_retry_at, refused.attempt_count) == ("refused", None, 0)
        assert "directory" in refused.error_message
        hook = db.session.get(Webhook, world["hooks"]["guest_in"])
        assert hook.enabled is True
        assert [d.status for d in _rows(world, "owner")] == ["success"]


def test_a_replay_for_a_directory_disabled_owner_is_refused(world, quiet_queue, monkeypatch):
    from tests.support import login_client
    with app.app_context():
        _emit(world)
        assert sorted(_pass(200)) == ["https://example.com/g", "https://example.com/o"]
        # The session authenticates while LDAP is off, then LDAP turns on
        # during the request (the race the replay-time check covers).
        db.session.get(User, world["owner"]).directory_disabled_at = datetime.utcnow()
        db.session.commit()
        row = _rows(world, "owner")[-1]
        url = f"/api/v1/webhooks/{row.webhook_id}/deliveries/{row.id}/replay"

        def enable_directory_check(delivery, webhook):
            monkeypatch.setenv("LDAP_ENABLED", "true")
            return False

        monkeypatch.setattr(wd, "refuse_without_access", enable_directory_check)
        resp = login_client(app, world["owner"], clear="pop").post(url)
    assert resp.status_code == 202, resp.get_data(as_text=True)
    body = resp.get_json()
    assert (body["status"], body["next_retry_at"]) == ("refused", None)
    with app.app_context():
        assert _pass(200) == []
        replay = db.session.get(WebhookDelivery, body["id"])
        assert replay.status == "refused" and "directory" in replay.error_message
        hook = db.session.get(Webhook, world["hooks"]["owner"])
        assert hook.enabled is True
