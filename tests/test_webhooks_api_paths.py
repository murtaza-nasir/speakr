"""Refusals and stored values of the webhook routes (src/api/webhooks.py).

Covered here, through the routes and on rows: a webhook of another user on
every route, the fields a new webhook needs, what a create and an update
store (name, URL, flags, events), the http rule on create and update, the
re-enable that ends an automatic pause, the delete with its deliveries, the
secret rotation without a grace period, the test delivery of a disabled
webhook, the delivery list (order, limit, owner), one delivery with its
payload, the replay of a delivery, and the per-user limit read from the
environment.

Other files cover the happy paths of create, list, rotate, test and replay
(test_webhooks.py), the signature and the rotation grace
(test_webhooks_v2.py), include_shared (test_webhooks_include_shared.py) and
the token scope (test_api_token_scopes.py).

URLs here are IP literals, so no name is resolved.

SHARED-DB: users, webhooks and deliveries made here are removed afterwards.
"""

import json
import os
import uuid
from datetime import datetime, timedelta
from functools import partial
from unittest.mock import patch

import pytest

from src.app import app, db
from src.models import User, Webhook, WebhookDelivery

from tests.support import LoginClient, login_client

app.config["WTF_CSRF_ENABLED"] = False

_client = partial(login_client, app, client_class=LoginClient)
URL = "https://8.8.8.8/hook"
GONE = 2_000_000_000
T0 = datetime(2026, 3, 1, 12, 0, 0)


@pytest.fixture
def cast():
    """An owner and a stranger, with makers of webhooks and deliveries."""
    with app.app_context():
        users = []
        for _ in range(2):
            s = uuid.uuid4().hex[:8]
            u = User(username=f"whp_{s}", email=f"whp_{s}@local.test", password="x")
            db.session.add(u)
            db.session.commit()
            users.append(u)
        owner, stranger = users
        ids = [u.id for u in users]

        def hook(user=owner, **fields):
            fields.setdefault("name", "kept name")
            fields.setdefault("url", URL)
            fields.setdefault("secret", "s" * 40)
            fields.setdefault("events", json.dumps(["recording.created"]))
            wh = Webhook(user_id=user.id, **fields)
            db.session.add(wh)
            db.session.commit()
            return wh

        def delivery(wh, **fields):
            fields.setdefault("event_id", str(uuid.uuid4()))
            fields.setdefault("event_type", "recording.created")
            fields.setdefault("payload", json.dumps({"id": fields["event_id"], "type": fields["event_type"],
                                                     "data": {"recording_id": 7}}))
            fields.setdefault("status", "delivered")
            d = WebhookDelivery(webhook_id=wh.id, **fields)
            db.session.add(d)
            db.session.commit()
            return d

        yield dict(owner=owner, stranger=stranger, hook=hook, delivery=delivery)

        db.session.rollback()
        hook_ids = [w.id for w in Webhook.query.filter(Webhook.user_id.in_(ids)).all()]
        if hook_ids:
            WebhookDelivery.query.filter(WebhookDelivery.webhook_id.in_(hook_ids)).delete(synchronize_session=False)
        Webhook.query.filter(Webhook.user_id.in_(ids)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(ids)).delete(synchronize_session=False)
        db.session.commit()


def refused(resp):
    return resp.status_code, (resp.get_json() or {}).get("code")


def _fresh():
    """Read what is committed: the test shares its session with the request,
    and a request ends with a rollback of whatever it did not commit."""
    db.session.rollback()
    db.session.expire_all()


def stored(webhook_id):
    _fresh()
    return db.session.get(Webhook, webhook_id)


def deliveries_of(webhook_id):
    _fresh()
    return WebhookDelivery.query.filter_by(webhook_id=webhook_id).order_by(WebhookDelivery.id).all()


def hooks_of(user):
    _fresh()
    return Webhook.query.filter_by(user_id=user.id).order_by(Webhook.id).all()


# --------------------------------------------------------------------------- #
# A webhook of another user
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("method,suffix,body", [
    ("get", "", None),
    ("patch", "", {"name": "taken over", "enabled": False}),
    ("delete", "", None),
    ("post", "/rotate-secret", None),
    ("post", "/test", None),
    ("get", "/deliveries", None),
    ("get", "/deliveries/{delivery}", None),
    ("post", "/deliveries/{delivery}/replay", None),
])
def test_a_webhook_of_another_user_is_not_found_and_left_as_it_was(cast, method, suffix, body):
    wh = cast["hook"]()
    d = cast["delivery"](wh)

    resp = getattr(_client(cast["stranger"]), method)(
        f"/api/v1/webhooks/{wh.id}" + suffix.format(delivery=d.id), json=body)

    assert refused(resp) == (404, "webhook_not_found")
    assert set(resp.get_json()) == {"error", "code"}
    row = stored(wh.id)
    assert (row.name, row.secret, row.enabled, row.previous_secret) == ("kept name", "s" * 40, True, None)
    assert [x.id for x in deliveries_of(wh.id)] == [d.id]


# --------------------------------------------------------------------------- #
# Create
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("change,code", [
    ({"name": None}, "name_required"),
    ({"name": "   "}, "name_required"),
    ({"url": None}, "url_required"),
    ({"url": "  "}, "url_required"),
    ({"events": None}, "invalid_events_list"),
    ({"events": []}, "invalid_events_list"),
    ({"events": "recording.created"}, "invalid_events_list"),
    ({"events": {"recording.created": True}}, "invalid_events_list"),
])
def test_no_webhook_is_created_without_a_name_a_url_and_a_list_of_events(cast, change, code):
    body = {"name": "n8n", "url": URL, "events": ["recording.created"], **change}
    resp = _client(cast["owner"]).post("/api/v1/webhooks", json=body)
    assert refused(resp) == (400, code)
    assert hooks_of(cast["owner"]) == []


def test_a_new_webhook_stores_the_trimmed_name_and_url_the_flags_and_each_event_once(cast):
    resp = _client(cast["owner"]).post("/api/v1/webhooks", json={
        "name": "  n8n prod  ", "url": f"  {URL}  ", "enabled": "false", "include_shared": True,
        "events": ["recording.deleted", "recording.created", "recording.deleted"],
    })
    assert resp.status_code == 201
    body = resp.get_json()
    row = stored(body["id"])
    assert (row.user_id, row.name, row.url) == (cast["owner"].id, "n8n prod", URL)
    assert (row.enabled, row.include_shared, row.allow_http, row.auto_paused) == (False, True, False, False)
    assert row.event_list == ["recording.deleted", "recording.created"]
    assert len(row.secret) >= 32 and body["secret"] == row.secret
    assert (body["name"], body["enabled"], body["events"]) == ("n8n prod", False, row.event_list)


def test_a_new_webhook_is_enabled_unless_the_request_says_otherwise(cast):
    resp = _client(cast["owner"]).post("/api/v1/webhooks", json={
        "name": "n8n", "url": URL, "events": ["recording.created"]})
    assert resp.status_code == 201
    row = stored(resp.get_json()["id"])
    assert (row.enabled, row.include_shared) == (True, False)


def test_a_long_name_is_cut_to_the_100_characters_the_column_holds(cast):
    resp = _client(cast["owner"]).post("/api/v1/webhooks", json={
        "name": "n" * 99 + "XYZ", "url": URL, "events": ["recording.created"]})
    assert resp.status_code == 201
    assert stored(resp.get_json()["id"]).name == "n" * 99 + "X"


@pytest.mark.xfail(strict=True, reason="a URL longer than 500 characters is checked whole and stored cut to 500, "
                                       "so deliveries go to a URL the user did not enter")
def test_a_url_longer_than_the_column_is_not_stored_cut(cast):
    long_url = URL + "?token=" + "t" * 500
    resp = _client(cast["owner"]).post("/api/v1/webhooks", json={
        "name": "long", "url": long_url, "events": ["recording.created"]})
    stored_urls = [w.url for w in hooks_of(cast["owner"])]
    assert resp.status_code == 400 and stored_urls == [] or stored_urls == [long_url]


def test_an_http_url_is_taken_on_create_only_with_allow_http(cast):
    client = _client(cast["owner"])
    body = {"name": "intranet", "url": "http://8.8.8.8/hook", "events": ["recording.created"]}

    plain = client.post("/api/v1/webhooks", json=body)
    assert plain.status_code == 400 and "error" in plain.get_json()
    assert hooks_of(cast["owner"]) == []

    allowed = client.post("/api/v1/webhooks", json={**body, "allow_http": True})
    assert allowed.status_code == 201
    row = stored(allowed.get_json()["id"])
    assert (row.url, row.allow_http) == ("http://8.8.8.8/hook", True)


@pytest.mark.parametrize("value,limit", [("abc", 10), ("0", 1), ("-3", 1), ("4", 4)])
def test_the_limit_of_webhooks_per_user_is_read_from_the_environment(cast, value, limit):
    with patch.dict(os.environ, {"WEBHOOK_MAX_PER_USER": value}):
        resp = _client(cast["owner"]).get("/api/v1/webhooks")
    assert resp.status_code == 200
    assert resp.get_json()["max_per_user"] == limit


def test_the_refusal_at_the_limit_names_the_count_and_creates_nothing(cast):
    first = cast["hook"]()
    with patch.dict(os.environ, {"WEBHOOK_MAX_PER_USER": "1"}):
        resp = _client(cast["owner"]).post("/api/v1/webhooks", json={
            "name": "second", "url": URL, "events": ["recording.created"]})
    assert refused(resp) == (409, "webhook_cap_reached")
    assert resp.get_json()["max_per_user"] == 1
    assert [w.id for w in hooks_of(cast["owner"])] == [first.id]


def test_the_webhooks_of_another_user_do_not_count_toward_the_limit(cast):
    cast["hook"](cast["stranger"])
    with patch.dict(os.environ, {"WEBHOOK_MAX_PER_USER": "1"}):
        resp = _client(cast["owner"]).post("/api/v1/webhooks", json={
            "name": "mine", "url": URL, "events": ["recording.created"]})
    assert resp.status_code == 201
    assert [w.name for w in hooks_of(cast["owner"])] == ["mine"]


# --------------------------------------------------------------------------- #
# Update
# --------------------------------------------------------------------------- #

def test_an_update_stores_the_trimmed_name_and_leaves_the_rest(cast):
    wh = cast["hook"]()
    resp = _client(cast["owner"]).patch(f"/api/v1/webhooks/{wh.id}", json={"name": "  renamed  "})
    assert resp.status_code == 200
    assert resp.get_json()["name"] == "renamed"
    assert "secret" not in resp.get_json()
    row = stored(wh.id)
    assert (row.name, row.url, row.event_list, row.enabled) == ("renamed", URL, ["recording.created"], True)


@pytest.mark.parametrize("name", ["", "   ", None])
def test_a_webhook_is_not_renamed_to_nothing(cast, name):
    wh = cast["hook"]()
    resp = _client(cast["owner"]).patch(f"/api/v1/webhooks/{wh.id}", json={"name": name})
    assert refused(resp) == (400, "name_empty")
    assert stored(wh.id).name == "kept name"


def test_an_update_stores_a_new_url(cast):
    wh = cast["hook"]()
    resp = _client(cast["owner"]).patch(f"/api/v1/webhooks/{wh.id}", json={"url": " https://1.1.1.1/new "})
    assert resp.status_code == 200
    row = stored(wh.id)
    assert (row.url, row.allow_http) == ("https://1.1.1.1/new", False)


@pytest.mark.parametrize("body", [
    {"url": "http://1.1.1.1/new"},                          # http without the flag
    {"url": "http://10.0.0.5/new", "allow_http": True},     # private address
    {"url": "ftp://1.1.1.1/new"},                           # not http(s)
])
def test_an_update_to_a_url_that_is_not_allowed_changes_nothing(cast, body):
    wh = cast["hook"]()
    resp = _client(cast["owner"]).patch(f"/api/v1/webhooks/{wh.id}", json={"name": "renamed", **body})
    assert resp.status_code == 400 and resp.get_json()["error"]
    row = stored(wh.id)
    assert (row.name, row.url, row.allow_http) == ("kept name", URL, False)


def test_an_update_takes_an_http_url_together_with_allow_http(cast):
    wh = cast["hook"]()
    resp = _client(cast["owner"]).patch(f"/api/v1/webhooks/{wh.id}",
                                        json={"url": "http://1.1.1.1/new", "allow_http": "true"})
    assert resp.status_code == 200
    row = stored(wh.id)
    assert (row.url, row.allow_http) == ("http://1.1.1.1/new", True)


def test_allow_http_alone_is_stored_for_a_webhook(cast):
    wh = cast["hook"]()
    resp = _client(cast["owner"]).patch(f"/api/v1/webhooks/{wh.id}", json={"allow_http": True})
    assert resp.status_code == 200
    row = stored(wh.id)
    assert (row.url, row.allow_http) == (URL, True)


def test_allow_http_is_not_switched_off_while_the_stored_url_is_http(cast):
    wh = cast["hook"](url="http://8.8.8.8/hook", allow_http=True)
    resp = _client(cast["owner"]).patch(f"/api/v1/webhooks/{wh.id}", json={"allow_http": False})
    assert resp.status_code == 400 and resp.get_json()["error"]
    row = stored(wh.id)
    assert (row.url, row.allow_http) == ("http://8.8.8.8/hook", True)


@pytest.mark.parametrize("events", [[], "recording.created", None])
def test_an_update_needs_a_list_of_events_when_it_names_events(cast, events):
    wh = cast["hook"]()
    resp = _client(cast["owner"]).patch(f"/api/v1/webhooks/{wh.id}", json={"events": events})
    assert refused(resp) == (400, "invalid_events_list")
    assert stored(wh.id).event_list == ["recording.created"]


def test_an_update_with_an_unknown_event_is_refused_with_its_name(cast):
    wh = cast["hook"]()
    resp = _client(cast["owner"]).patch(f"/api/v1/webhooks/{wh.id}",
                                        json={"events": ["recording.deleted", "recording.exploded"]})
    assert resp.status_code == 400
    assert "recording.exploded" in resp.get_json()["error"]
    assert stored(wh.id).event_list == ["recording.created"]


@pytest.mark.xfail(strict=True, reason="PATCH with events that are not strings (e.g. [7]) answers 200 and "
                                       "stores an empty subscription list; POST refuses the same list with 400")
def test_an_update_with_events_that_are_not_names_is_refused(cast):
    wh = cast["hook"]()
    resp = _client(cast["owner"]).patch(f"/api/v1/webhooks/{wh.id}", json={"events": [7]})
    assert resp.status_code == 400
    assert stored(wh.id).event_list == ["recording.created"]


@pytest.mark.parametrize("enabled,paused_after", [(True, False), (False, True)])
def test_only_enabling_a_webhook_ends_its_automatic_pause(cast, enabled, paused_after):
    wh = cast["hook"](enabled=False, auto_paused=True)
    resp = _client(cast["owner"]).patch(f"/api/v1/webhooks/{wh.id}", json={"enabled": enabled})
    assert resp.status_code == 200
    assert (resp.get_json()["enabled"], resp.get_json()["auto_paused"]) == (enabled, paused_after)
    row = stored(wh.id)
    assert (row.enabled, row.auto_paused) == (enabled, paused_after)


# --------------------------------------------------------------------------- #
# Delete
# --------------------------------------------------------------------------- #

def test_a_delete_removes_the_webhook_with_its_deliveries_and_no_other(cast):
    wh = cast["hook"]()
    other = cast["hook"](name="other")
    cast["delivery"](wh)
    kept = cast["delivery"](other)
    wh_id = wh.id

    resp = _client(cast["owner"]).delete(f"/api/v1/webhooks/{wh_id}")

    assert (resp.status_code, resp.data) == (204, b"")
    assert [w.id for w in hooks_of(cast["owner"])] == [other.id]
    assert deliveries_of(wh_id) == []
    assert [d.id for d in deliveries_of(other.id)] == [kept.id]
    assert refused(_client(cast["owner"]).get(f"/api/v1/webhooks/{wh_id}")) == (404, "webhook_not_found")


# --------------------------------------------------------------------------- #
# Secret rotation
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("hours", ["0", "-1"])
def test_a_rotation_without_a_grace_period_drops_the_old_secret_at_once(cast, hours):
    wh = cast["hook"](previous_secret="older", previous_secret_expires_at=datetime.utcnow() + timedelta(hours=5))
    with patch.dict(os.environ, {"WEBHOOK_SECRET_GRACE_HOURS": hours}):
        resp = _client(cast["owner"]).post(f"/api/v1/webhooks/{wh.id}/rotate-secret")
    assert resp.status_code == 200
    body = resp.get_json()
    row = stored(wh.id)
    assert row.secret == body["secret"] != "s" * 40
    assert (row.previous_secret, row.previous_secret_expires_at) == (None, None)
    assert body["previous_secret_valid_until"] is None


@pytest.mark.parametrize("hours,expected", [("abc", 24.0), ("0.5", 0.5)])
def test_the_grace_period_of_a_rotation_is_read_from_the_environment(cast, hours, expected):
    wh = cast["hook"]()
    before = datetime.utcnow()
    with patch.dict(os.environ, {"WEBHOOK_SECRET_GRACE_HOURS": hours}):
        resp = _client(cast["owner"]).post(f"/api/v1/webhooks/{wh.id}/rotate-secret")
    after = datetime.utcnow()
    assert resp.status_code == 200
    row = stored(wh.id)
    assert row.previous_secret == "s" * 40
    assert before + timedelta(hours=expected) <= row.previous_secret_expires_at <= after + timedelta(hours=expected)


# --------------------------------------------------------------------------- #
# Test delivery
# --------------------------------------------------------------------------- #

def test_no_test_delivery_is_queued_for_a_disabled_webhook(cast):
    wh = cast["hook"](enabled=False)
    resp = _client(cast["owner"]).post(f"/api/v1/webhooks/{wh.id}/test")
    assert refused(resp) == (409, "webhook_disabled")
    assert deliveries_of(wh.id) == []


def test_a_test_delivery_is_due_at_once_and_names_the_webhook_and_the_user(cast):
    wh = cast["hook"](events="[]")
    before = datetime.utcnow()
    resp = _client(cast["owner"]).post(f"/api/v1/webhooks/{wh.id}/test")
    assert resp.status_code == 202
    [d] = deliveries_of(wh.id)
    envelope = json.loads(d.payload)
    assert (d.id, d.status, d.event_type, d.attempt_count) == (resp.get_json()["id"], "pending", "webhook.test", 0)
    assert before <= d.next_retry_at <= datetime.utcnow()
    assert (envelope["id"], envelope["type"], envelope["user_id"]) == (d.event_id, "webhook.test", cast["owner"].id)
    assert envelope["data"]["webhook_id"] == wh.id


# --------------------------------------------------------------------------- #
# Deliveries
# --------------------------------------------------------------------------- #

def test_the_deliveries_of_a_webhook_are_listed_newest_first_without_those_of_another(cast):
    wh = cast["hook"]()
    other = cast["hook"](name="other")
    middle = cast["delivery"](wh, created_at=T0 + timedelta(minutes=1))
    oldest = cast["delivery"](wh, created_at=T0)
    newest = cast["delivery"](wh, created_at=T0 + timedelta(minutes=2), status="failed",
                              response_status=503, error_message="HTTP 503")
    cast["delivery"](other, created_at=T0 + timedelta(minutes=3))

    resp = _client(cast["owner"]).get(f"/api/v1/webhooks/{wh.id}/deliveries")

    assert resp.status_code == 200
    body = resp.get_json()
    assert [d["id"] for d in body["deliveries"]] == [newest.id, middle.id, oldest.id]
    assert body["limit"] == 50
    first = body["deliveries"][0]
    assert (first["status"], first["response_status"], first["error_message"]) == ("failed", 503, "HTTP 503")
    assert "payload" not in first


@pytest.mark.parametrize("asked,limit,listed", [
    ("2", 2, 2), ("0", 1, 1), ("-5", 1, 1), ("999", 200, 3), ("abc", 50, 3)])
def test_the_delivery_list_holds_the_limit_asked_between_1_and_200(cast, asked, limit, listed):
    wh = cast["hook"]()
    made = [cast["delivery"](wh, created_at=T0 + timedelta(minutes=i)) for i in range(3)]

    resp = _client(cast["owner"]).get(f"/api/v1/webhooks/{wh.id}/deliveries?limit={asked}")

    body = resp.get_json()
    assert (resp.status_code, body["limit"]) == (200, limit)
    assert [d["id"] for d in body["deliveries"]] == [d.id for d in reversed(made)][:listed]


def test_one_delivery_is_shown_with_the_body_that_was_sent(cast):
    wh = cast["hook"]()
    d = cast["delivery"](wh, payload='{"id":"e1","type":"recording.created","data":{"recording_id":7}}')
    resp = _client(cast["owner"]).get(f"/api/v1/webhooks/{wh.id}/deliveries/{d.id}")
    assert resp.status_code == 200
    body = resp.get_json()
    assert (body["id"], body["webhook_id"], body["event_id"]) == (d.id, wh.id, d.event_id)
    assert body["payload"] == '{"id":"e1","type":"recording.created","data":{"recording_id":7}}'


@pytest.mark.parametrize("method,suffix", [("get", ""), ("post", "/replay")])
@pytest.mark.parametrize("which", ["of another webhook", "unknown"])
def test_a_delivery_is_reached_only_through_its_own_webhook(cast, method, suffix, which):
    wh = cast["hook"]()
    other = cast["hook"](name="other")
    d = cast["delivery"](other)
    delivery_id = d.id if which == "of another webhook" else GONE

    resp = getattr(_client(cast["owner"]), method)(f"/api/v1/webhooks/{wh.id}/deliveries/{delivery_id}{suffix}")

    assert refused(resp) == (404, "delivery_not_found")
    assert "payload" not in resp.get_json()
    assert deliveries_of(wh.id) == []
    assert [x.id for x in deliveries_of(other.id)] == [d.id]


def test_a_replay_queues_a_new_delivery_with_a_new_id_and_time_in_the_same_body(cast):
    wh = cast["hook"]()
    src = cast["delivery"](wh, status="permanent_failure", attempt_count=6, response_status=410, payload=json.dumps({
        "id": "old-id", "type": "recording.created", "timestamp": "2026-01-01T00:00:00Z",
        "occurred_at": "2026-01-01T00:00:00Z", "user_id": 5, "data": {"recording_id": 7}}))
    before = datetime.utcnow()

    resp = _client(cast["owner"]).post(f"/api/v1/webhooks/{wh.id}/deliveries/{src.id}/replay")

    assert resp.status_code == 202
    old, new = deliveries_of(wh.id)
    assert (old.id, old.status, old.attempt_count) == (src.id, "permanent_failure", 6)
    assert (new.id, new.status, new.attempt_count, new.response_status) == (resp.get_json()["id"], "pending", 0, None)
    assert new.event_type == "recording.created"
    assert before <= new.next_retry_at <= datetime.utcnow()
    envelope = json.loads(new.payload)
    assert envelope["id"] == new.event_id != old.event_id
    assert envelope["replayed_from"] == old.event_id
    assert envelope["timestamp"] == envelope["occurred_at"] != "2026-01-01T00:00:00Z"
    assert before <= datetime.fromisoformat(envelope["timestamp"].rstrip("Z")) <= datetime.utcnow()
    assert (envelope["type"], envelope["user_id"], envelope["data"]) == ("recording.created", 5, {"recording_id": 7})
    assert ": " not in new.payload and ", " not in new.payload


@pytest.mark.parametrize("payload", ["not json", '["a","list"]'])
def test_a_delivery_whose_stored_body_is_no_envelope_is_replayed_as_it_is(cast, payload):
    wh = cast["hook"]()
    src = cast["delivery"](wh, payload=payload, event_type="recording.deleted")

    resp = _client(cast["owner"]).post(f"/api/v1/webhooks/{wh.id}/deliveries/{src.id}/replay")

    assert resp.status_code == 202
    old, new = deliveries_of(wh.id)
    assert (new.payload, new.event_type, new.status) == (payload, "recording.deleted", "pending")
    assert new.event_id != old.event_id
