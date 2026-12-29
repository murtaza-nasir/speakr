"""External references and the new upload fields (mailr spec G8).

A reference links a recording to an item in another system and belongs to
one user: the owner and a share recipient each see only their own. The API
upload takes participants, references, an idempotency key and strict mode.

SHARED-DB: users, tokens, tags, folders, shares, webhooks, recordings and
stored media are removed afterwards.
"""

import json
import os
import sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import Recording, RecordingExternalRef, Webhook, WebhookDelivery

EVENT = {"system": "mailr", "kind": "event", "ref": "5f1c@example.com@2026-10-06T15:00:00Z",
         "url": "https://mail.example.com/calendar/event/5f1c", "label": "Weekly sync (6 Oct)"}


from tests.api_v1_external_refs_support import world, _h, _no_media_tools, _upload  # noqa: F401  (fixture)




def _url(world, suffix=""):
    return f"/api/v1/recordings/{world['rec']}/external-refs{suffix}"


# ------------------------------------------------------------ refs

def test_create_is_idempotent_and_listed(world):
    with app.test_client() as c:
        first = c.post(_url(world), json=EVENT, headers=_h(world))
        again = c.post(_url(world), json=EVENT, headers=_h(world))
        listed = c.get(_url(world), headers=_h(world)).get_json()["external_refs"]
        detail = c.get(f"/api/v1/recordings/{world['rec']}", headers=_h(world)).get_json()
    assert first.status_code == 201 and again.status_code == 200
    assert again.get_json()["id"] == first.get_json()["id"]
    assert [r["ref"] for r in listed] == [EVENT["ref"]] and listed[0]["created_at"].endswith("Z")
    assert [r["id"] for r in detail["external_refs"]] == [first.get_json()["id"]]


def test_replace_by_system_and_delete(world):
    with app.test_client() as c:
        c.post(_url(world), json=dict(EVENT, system="other"), headers=_h(world))
        c.post(_url(world), json=EVENT, headers=_h(world))
        replaced = c.put(_url(world, "?system=mailr"), headers=_h(world), json={"external_refs": [
            {"system": "mailr", "kind": "conversation", "ref": "conv-1"},
            {"system": "mailr", "kind": "conversation", "ref": "conv-1"}]})
        refs = replaced.get_json()["external_refs"]
        assert replaced.status_code == 200
        assert sorted((r["system"], r["ref"]) for r in refs) == [("mailr", "conv-1"), ("other", EVENT["ref"])]
        mixed = c.put(_url(world, "?system=mailr"), headers=_h(world),
                      json={"external_refs": [dict(EVENT, system="other")]})
        assert mixed.status_code == 400
        conv = next(r for r in refs if r["ref"] == "conv-1")
        assert c.delete(_url(world, f"/{conv['id']}"), headers=_h(world)).status_code == 204
        assert c.delete(_url(world, f"/{conv['id']}"), headers=_h(world)).status_code == 404


def test_list_filter_by_ref(world):
    with app.test_client() as c:
        c.post(_url(world), json=EVENT, headers=_h(world))
        found = c.get(f"/api/v1/recordings?external_system=mailr&external_ref={EVENT['ref']}",
                      headers=_h(world)).get_json()["recordings"]
        kind = c.get(f"/api/v1/recordings?external_system=mailr&external_ref={EVENT['ref']}&external_kind=conversation",
                     headers=_h(world)).get_json()["recordings"]
        lone = c.get("/api/v1/recordings?external_system=mailr", headers=_h(world))
    assert [r["id"] for r in found] == [world["rec"]] and found[0]["external_refs"][0]["ref"] == EVENT["ref"]
    assert kind == [] and lone.status_code == 400


def test_refs_are_private_per_user(world):
    with app.test_client() as c:
        assert c.post(_url(world), json=EVENT, headers=_h(world)).status_code == 201
        assert c.get(_url(world), headers=_h(world, "guest")).get_json()["external_refs"] == []
        mine = c.post(_url(world), json=dict(EVENT, ref="guest-own"), headers=_h(world, "guest")).get_json()
        assert [r["ref"] for r in c.get(_url(world), headers=_h(world)).get_json()["external_refs"]] == [EVENT["ref"]]
        owner_ref = c.get(_url(world), headers=_h(world)).get_json()["external_refs"][0]["id"]
        assert c.delete(_url(world, f"/{owner_ref}"), headers=_h(world, "guest")).status_code == 404
        assert mine["ref"] == "guest-own"


def test_the_limit_is_fifty(world):
    with app.app_context():
        for i in range(50):
            db.session.add(RecordingExternalRef(recording_id=world["rec"], user_id=world["owner"],
                                                system="mailr", kind="k", ref=f"r{i}"))
        db.session.commit()
    with app.test_client() as c:
        resp = c.post(_url(world), json=EVENT, headers=_h(world))
    assert resp.status_code == 409 and resp.get_json()["code"] == "conflict"


@pytest.mark.parametrize("bad", [
    dict(EVENT, url="javascript:alert(1)"), dict(EVENT, url="ftp://x"), dict(EVENT, system="Mailr"),
    dict(EVENT, kind=""), dict(EVENT, ref=""), dict(EVENT, ref="x" * 501), dict(EVENT, label="x" * 201),
])
def test_validation(world, bad):
    with app.test_client() as c:
        resp = c.post(_url(world), json=bad, headers=_h(world))
    assert resp.status_code == 400 and resp.get_json()["code"] == "invalid_parameter"


def test_a_ref_change_moves_updated_at_and_fires_a_webhook(world):
    with app.app_context():
        r = db.session.get(Recording, world["rec"])
        r.updated_at = datetime(2020, 1, 1)
        hook = Webhook(user_id=world["owner"], name="m", url="https://example.com/h", secret="s" * 40,
                       events=json.dumps(["recording.updated"]))
        db.session.add(hook)
        db.session.commit()
        hook_id = hook.id
    with app.test_client() as c:
        c.post(_url(world), json=EVENT, headers=_h(world))
    with app.app_context():
        assert db.session.get(Recording, world["rec"]).updated_at > datetime(2025, 1, 1)
        payloads = [json.loads(d.payload)["data"] for d in WebhookDelivery.query.filter_by(webhook_id=hook_id)]
    assert [p["fields_changed"] for p in payloads] == [["external_refs"]]
    assert [x["ref"] for x in payloads[0]["external_refs"]] == [EVENT["ref"]]


# ------------------------------------------------------------ upload





def test_an_upload_with_every_field(world):
    with _no_media_tools():
        resp = _upload(world, title="Weekly sync", participants="Dana, Omar", meeting_date="2026-10-06T15:00:00Z",
                       folder_id=str(world["folder"]), **{"tag_ids[0]": str(world["mine"])},
                       external_refs=json.dumps([EVENT]), idempotency_key="msg-1:part-2")
    body = resp.get_json()
    assert resp.status_code == 202, body
    assert body["ignored"] == {"tag_ids": [], "tag_names": [], "folder_id": None, "folder_name": None}
    assert [r["ref"] for r in body["external_refs"]] == [EVENT["ref"]]
    with app.test_client() as c:
        listed = c.get(f"/api/v1/recordings?external_system=mailr&external_ref={EVENT['ref']}",
                       headers=_h(world)).get_json()["recordings"]
    item = next(r for r in listed if r["id"] == body["id"])
    assert (item["title"], item["participants"], item["folder_id"]) == ("Weekly sync", "Dana, Omar", world["folder"])
    assert item["meeting_date"].startswith("2026-10-06T15:00:00") and [t["id"] for t in item["tags"]] == [world["mine"]]


def test_a_repeat_with_the_same_key_creates_nothing(world):
    with _no_media_tools() as enqueue:
        first = _upload(world, idempotency_key="msg-9")
        second = _upload(world, idempotency_key="msg-9")
        assert enqueue.call_count == 1
    assert second.status_code == 200 and second.get_json()["idempotent_replay"] is True
    assert second.get_json()["id"] == first.get_json()["id"]
    with app.app_context():
        assert Recording.query.filter_by(user_id=world["owner"], upload_idempotency_key="msg-9").count() == 1
    with _no_media_tools():
        other_user = _upload(world, who="guest", idempotency_key="msg-9")
    assert other_user.get_json()["id"] != first.get_json()["id"]


def test_an_old_key_does_not_replay(world):
    with _no_media_tools():
        first = _upload(world, idempotency_key="msg-old")
    with app.app_context():
        r = db.session.get(Recording, first.get_json()["id"])
        r.created_at = datetime.utcnow() - timedelta(hours=25)
        db.session.commit()
    with _no_media_tools():
        second = _upload(world, idempotency_key="msg-old")
    assert second.status_code == 202 and second.get_json()["id"] != first.get_json()["id"]
    with app.app_context():
        keys = {r.id: r.upload_idempotency_key for r in Recording.query.filter_by(user_id=world["owner"])}
    assert keys[first.get_json()["id"]] is None and keys[second.get_json()["id"]] == "msg-old"


def test_strict_and_lenient_tags(world):
    with _no_media_tools():
        strict = _upload(world, strict="true", **{"tag_ids[0]": str(world["theirs"])})
        lenient = _upload(world, **{"tag_ids[0]": str(world["theirs"]), "tag_ids[1]": str(world["mine"])})
    assert strict.status_code == 400 and strict.get_json()["ignored"]["tag_ids"] == [world["theirs"]]
    assert lenient.status_code == 202 and lenient.get_json()["ignored"]["tag_ids"] == [world["theirs"]]


@pytest.mark.parametrize("fields", [{"participants": "x" * 501}, {"external_refs": "not json"},
                                    {"external_refs": json.dumps([dict(EVENT, url="javascript:x")])},
                                    {"idempotency_key": "k" * 101}])
def test_bad_upload_fields(world, fields):
    with _no_media_tools():
        resp = _upload(world, **fields)
    assert resp.status_code == 400 and resp.get_json()["code"] == "invalid_parameter"


# ------------------------------------------------------------ metadata limits (#624)

from src.utils.metadata_limits import NOTES_MAX_CHARS, PARTICIPANTS_MAX_CHARS, SUMMARY_MAX_CHARS


def _patch(world, body):
    with app.test_client() as c:
        return c.patch(f"/api/v1/recordings/{world['rec']}", json=body, headers=_h(world))


def _stored(world):
    with app.app_context():
        r = db.session.get(Recording, world["rec"])
        return r.participants, r.notes, r.summary


def test_patch_rejects_oversized_participants(world):
    assert _patch(world, {"participants": "Dana, Omar"}).status_code == 200
    resp = _patch(world, {"participants": "x" * (PARTICIPANTS_MAX_CHARS + 1)})
    assert resp.status_code == 400 and resp.get_json()["code"] == "invalid_parameter"
    assert "participants" in resp.get_json()["error"]
    assert _stored(world)[0] == "Dana, Omar"
    assert _patch(world, {"participants": "x" * PARTICIPANTS_MAX_CHARS}).status_code == 200
    assert _stored(world)[0] == "x" * PARTICIPANTS_MAX_CHARS


@pytest.mark.parametrize("field,limit", [("notes", NOTES_MAX_CHARS), ("summary", SUMMARY_MAX_CHARS)])
def test_patch_rejects_oversized_text_fields(world, field, limit):
    resp = _patch(world, {field: "x" * (limit + 1)})
    assert resp.status_code == 400 and resp.get_json()["code"] == "invalid_parameter"
    assert _stored(world)[1:] == (None, None)
    assert _patch(world, {field: "x" * limit}).status_code == 200


@pytest.mark.parametrize("body", [{"title": {"a": 1}}, {"summary": ["a"]}, {"notes": 123}, {"participants": 5}])
def test_patch_rejects_non_string_metadata(world, body):
    resp = _patch(world, body)
    assert resp.status_code == 400 and resp.is_json and resp.get_json()["code"] == "invalid_parameter"
    with app.app_context():
        assert db.session.get(Recording, world["rec"]).title == "Sync"


def test_patch_takes_null_and_a_clipped_title(world):
    resp = _patch(world, {"title": "t" * 300, "notes": None, "summary": None, "participants": None})
    assert resp.status_code == 200 and len(resp.get_json()["recording"]["title"]) == 200


@pytest.mark.skipif(os.environ.get("PYTEST_DATABASE_URI", "").startswith("postgresql"),
                    reason="participants is VARCHAR(500): PostgreSQL refuses a longer value, SQLite stores it")
def test_an_unchanged_stored_value_does_not_block_a_patch(world):
    # The pipeline may store a longer participant list than a client may write.
    with app.app_context():
        db.session.get(Recording, world["rec"]).participants = "p" * 600
        db.session.commit()
    assert _patch(world, {"participants": "p" * 600, "notes": "n"}).status_code == 200


def test_put_notes_and_summary_are_bounded(world):
    with app.test_client() as c:
        base = f"/api/v1/recordings/{world['rec']}"
        for field, limit in (("notes", NOTES_MAX_CHARS), ("summary", SUMMARY_MAX_CHARS)):
            resp = c.put(f"{base}/{field}", json={field: "x" * (limit + 1)}, headers=_h(world))
            assert resp.status_code == 400 and resp.get_json()["code"] == "invalid_parameter"
            resp = c.put(f"{base}/{field}", json={field: ["x"]}, headers=_h(world))
            assert resp.status_code == 400 and resp.get_json()["code"] == "invalid_parameter"
            assert c.put(f"{base}/{field}", json={field: "fine"}, headers=_h(world)).status_code == 200
    assert _stored(world)[1:] == ("fine", "fine")
