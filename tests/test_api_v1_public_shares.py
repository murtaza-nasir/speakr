"""Public share links in API v1 (mailr spec G10) and their webhooks (W5).

SHARED-DB: users, tokens, shares, webhooks and the recording are removed afterwards.
"""

import json
import os
import secrets
import sys
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import APIToken, Recording, Share, User, Webhook, WebhookDelivery
from src.utils.token_auth import hash_token

@pytest.fixture
def world():
    with app.app_context():
        s = secrets.token_hex(4)
        owner = User(username=f"ps_{s}", email=f"ps_{s}@local.test", password="x", can_share_publicly=True)
        other = User(username=f"pso_{s}", email=f"pso_{s}@local.test", password="x")
        db.session.add_all([owner, other])
        db.session.commit()
        rec = Recording(user_id=owner.id, title="Sync", status="COMPLETED", original_filename="s.wav",
                        summary="## Summary", notes="PRIVATE NOTES")
        db.session.add(rec)
        db.session.commit()
        tokens = {}
        for key, user, scopes in (("share", owner, ["read", "share"]), ("write", owner, ["read", "write"]),
                                  ("other", other, None)):
            p = f"tok-{secrets.token_urlsafe(16)}"
            db.session.add(APIToken(user_id=user.id, token_hash=hash_token(p), name=key, scopes=json.dumps(scopes) if scopes else None))
            tokens[key] = p
        hook = Webhook(user_id=owner.id, name="h", url="https://example.com/h", secret="s" * 40,
                       events=json.dumps(["recording.share.created", "recording.share.revoked"]))
        db.session.add(hook)
        db.session.commit()
        ids = dict(owner=owner.id, other=other.id, rec=rec.id, tokens=tokens, hook=hook.id)
    yield ids
    with app.app_context():
        db.session.rollback()
        WebhookDelivery.query.filter_by(webhook_id=ids["hook"]).delete()
        Webhook.query.filter_by(id=ids["hook"]).delete()
        Share.query.filter_by(recording_id=ids["rec"]).delete()
        Recording.query.filter_by(id=ids["rec"]).delete()
        APIToken.query.filter(APIToken.user_id.in_([ids["owner"], ids["other"]])).delete(synchronize_session=False)
        User.query.filter(User.id.in_([ids["owner"], ids["other"]])).delete(synchronize_session=False)
        db.session.commit()


def _post(world, body=None, token="share", secure=True):
    with app.test_client() as c:
        return c.post(f"/api/v1/recordings/{world['rec']}/share", json=body or {},
                      headers={"Authorization": f"Bearer {world['tokens'][token]}"},
                      base_url="https://localhost" if secure else "http://localhost")


def test_create_then_reuse_without_changing_flags(world):
    with patch.dict(os.environ, {"APP_BASE_URL": ""}):
        first = _post(world)
    body = first.get_json()
    assert first.status_code == 201 and body["existing"] is False
    assert (body["share"]["share_summary"], body["share"]["share_notes"]) == (True, False)
    assert body["share_url"].startswith("/share/")
    again = _post(world, {"share_notes": True})
    assert again.status_code == 200 and again.get_json()["existing"] is True
    assert again.get_json()["flags_differ"] is True and again.get_json()["share"]["share_notes"] is False
    with app.app_context():
        assert Share.query.filter_by(recording_id=world["rec"]).one().share_notes is False


@pytest.fixture
def attachments_on():
    """Attachments are off on a new install: turned on as an administrator does."""
    from src.models import SystemSetting
    from src.utils import system_settings
    with app.app_context():
        row = SystemSetting.query.filter_by(key="enable_attachments").first()
        before = row.value if row else None
        system_settings.save("enable_attachments", "true")
    yield
    with app.app_context():
        system_settings.save("enable_attachments", before)


def test_a_link_cannot_include_files_while_attachments_are_off(world):
    refused = _post(world, {"share_attachments": True})
    assert refused.status_code == 403 and refused.get_json()["code"] == "public_attachments_disabled"
    created = _post(world)
    assert created.status_code == 201 and created.get_json()["share"]["share_attachments"] is False


def test_attachments_are_opt_in_on_new_and_reused_links(world, attachments_on):
    first = _post(world).get_json()
    assert first["share"]["share_attachments"] is False
    assert _post(world, {"share_attachments": "false"}).status_code == 400
    reuse = _post(world, {"share_attachments": True}).get_json()
    assert reuse["flags_differ"] and not reuse["share"]["share_attachments"]
    changed = _post(world, {"share_attachments": True, "update_existing": True}).get_json()
    assert changed["share"]["share_attachments"] and not changed["flags_differ"]
    assert _post(world).get_json()["flags_differ"]
    assert not _post(world, {"force_new": True}).get_json()["share"]["share_attachments"]


def test_update_existing_and_force_new(world):
    _post(world)
    updated = _post(world, {"share_notes": True, "update_existing": True})
    assert updated.status_code == 200 and updated.get_json()["share"]["share_notes"] is True
    assert updated.get_json()["flags_differ"] is False
    fresh = _post(world, {"force_new": True})
    assert fresh.status_code == 201 and fresh.get_json()["share"]["id"] != updated.get_json()["share"]["id"]
    with app.test_client() as c:
        listed = c.get(f"/api/v1/recordings/{world['rec']}/shares",
                       headers={"Authorization": f"Bearer {world['tokens']['share']}"}).get_json()["shares"]
    assert len(listed) == 2 and all(s["share_url"] for s in listed)


@pytest.mark.parametrize("case,code", [("plain_http", "https_required"), ("off", "feature_disabled"),
                                       ("no_permission", "not_permitted")])
def test_refusals(world, case, code):
    if case == "off":
        with app.app_context():
            from src.models import SystemSetting
            SystemSetting.set_setting('enable_public_sharing', 'false', setting_type='boolean')
        try:
            resp = _post(world)
        finally:
            with app.app_context():
                from src.models import SystemSetting
                SystemSetting.set_setting('enable_public_sharing', 'true', setting_type='boolean')
    elif case == "no_permission":
        with app.app_context():
            db.session.get(User, world["owner"]).can_share_publicly = False
            db.session.commit()
        resp = _post(world)
    else:
        resp = _post(world, secure=False)
    assert resp.status_code == 403 and resp.get_json()["code"] == code


def test_non_owner_and_scope(world):
    assert _post(world, token="other").status_code == 404
    resp = _post(world, token="write")
    assert resp.status_code == 403 and resp.get_json()["code"] == "insufficient_scope"


def test_revoke_and_webhooks(world):
    share_id = _post(world).get_json()["share"]["id"]
    with app.test_client() as c:
        assert c.delete(f"/api/v1/shares/{share_id}", headers={"Authorization": f"Bearer {world['tokens']['other']}"}).status_code == 404
        assert c.delete(f"/api/v1/shares/{share_id}", headers={"Authorization": f"Bearer {world['tokens']['share']}"}).status_code == 204
    with app.app_context():
        events = [(d.event_type, json.loads(d.payload)["data"]["share_id"])
                  for d in WebhookDelivery.query.filter_by(webhook_id=world["hook"]).order_by(WebhookDelivery.id)]
    assert events == [("recording.share.created", share_id), ("recording.share.revoked", share_id)]


def test_an_expired_link_is_gone(world):
    body = _post(world, {"expires_in_days": 7}).get_json()
    assert body["share"]["expires_at"].endswith("Z")
    path = "/share/" + body["share_url"].rsplit("/share/", 1)[1]
    with app.test_client() as c:
        assert c.get(path).status_code == 200
        with app.app_context():
            share = db.session.get(Share, body["share"]["id"])
            share.expires_at = datetime.utcnow() - timedelta(minutes=1)
            db.session.commit()
        assert c.get(path).status_code == 404
    assert _post(world, {"expires_in_days": 0}).status_code == 400


FORGED = {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "attacker.example"}


def test_share_url_and_list_use_app_base_url(world):
    """#498: with APP_BASE_URL set, X-Forwarded-Host does not pick the link's host."""
    with patch.dict(os.environ, {"APP_BASE_URL": "https://speakr.example.com/"}):
        with app.test_client() as c:
            auth = {"Authorization": f"Bearer {world['tokens']['share']}"}
            made = c.post(f"/api/v1/recordings/{world['rec']}/share", json={},
                          headers={**auth, **FORGED}, base_url="http://localhost")
            listed = c.get(f"/api/v1/recordings/{world['rec']}/shares",
                           headers={**auth, "X-Forwarded-Host": "other.example"})
    assert made.status_code == 201
    urls = [made.get_json()["share_url"]] + [s["share_url"] for s in listed.get_json()["shares"]]
    assert all(u.startswith("https://speakr.example.com/share/") for u in urls), urls


def test_share_url_requires_app_base_url(world):
    """Without APP_BASE_URL the link is relative: the request Host is not trusted."""
    with patch.dict(os.environ, {"APP_BASE_URL": ""}):
        made = _post(world)
    assert made.status_code == 201
    url = made.get_json()["share_url"]
    assert url.startswith("/share/") and "localhost" not in url and "attacker" not in url


def test_http_app_base_url_refuses_even_with_a_forwarded_proto(world):
    """#498: APP_BASE_URL decides the scheme of the link, so the gate follows it."""
    with patch.dict(os.environ, {"APP_BASE_URL": "http://speakr.example.com"}):
        with app.test_client() as c:
            resp = c.post(f"/api/v1/recordings/{world['rec']}/share", json={},
                          headers={"Authorization": f"Bearer {world['tokens']['share']}", **FORGED},
                          base_url="https://localhost")
    assert resp.status_code == 403 and resp.get_json()["code"] == "https_required"
    with app.app_context():
        assert Share.query.filter_by(recording_id=world["rec"]).count() == 0
