"""Webhook dispatch behaviour that no test read (src/services/webhook_dispatch.py).

A mutation run found it: the retry schedule as the dispatcher applies it, the
attempt limit, what a delivery record stores after an attempt, which deliveries
are due, the trial deliveries of a paused webhook, the merge of repeated
recording.updated events, the headers of the request, the switches read from
the environment, and the checks that were only reached through real sockets
(the peer check of an HTTPS connection, the allowlist match).

No test here opens a socket or resolves a name: the POST and the resolution
are replaced, and the dispatcher runs as one pass.

SHARED-DB: a dispatcher pass attempts every due delivery in the database, so
the assertions read only the rows of the test, which are removed afterwards.
"""

import json
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
import requests
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError

from src.app import app, db
from src.models import InternalShare, Recording, User, Webhook, WebhookDelivery
from src.services import webhook_dispatch as wd

# Older than the delivery of any other test: first in the dispatcher's order.
OLD = datetime(2001, 1, 1)
PAYLOAD = '{"id":"x","type":"recording.created","data":{}}'
ZERO = {"attempted": 0, "success": 0, "failed": 0, "permanent_failure": 0}


@pytest.fixture
def hooks():
    users, made = [], []

    def hook(events=("recording.created",), **fields):
        s = uuid.uuid4().hex[:8]
        user = User(username=f"gw_{s}", email=f"gw_{s}@local.test", password="x")
        db.session.add(user)
        db.session.commit()
        wh = Webhook(user_id=user.id, name="t", url="https://hooks.example.test/in", secret="s" * 40, **fields)
        wh.event_list = list(events)
        db.session.add(wh)
        db.session.commit()
        users.append(user.id)
        made.append(wh.id)
        return wh

    def recording(wh, **fields):
        rec = Recording(user_id=wh.user_id, title="Board call", original_filename="board.wav", status="COMPLETED",
                        file_size=2048, **fields)
        db.session.add(rec)
        db.session.commit()
        return rec

    hook.recording = recording
    with app.app_context():
        yield hook
        db.session.rollback()
        InternalShare.query.filter(InternalShare.owner_id.in_(users)).delete(synchronize_session=False)
        Recording.query.filter(Recording.user_id.in_(users)).delete(synchronize_session=False)
        WebhookDelivery.query.filter(WebhookDelivery.webhook_id.in_(made)).delete(synchronize_session=False)
        Webhook.query.filter(Webhook.id.in_(made)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(users)).delete(synchronize_session=False)
        db.session.commit()


def _delivery(webhook_id, created_at=OLD, due=OLD, **fields):
    fields.setdefault("status", "pending")
    d = WebhookDelivery(webhook_id=webhook_id, event_id=str(uuid.uuid4()), event_type="recording.created",
                        payload=PAYLOAD, next_retry_at=due, created_at=created_at, **fields)
    db.session.add(d)
    db.session.commit()
    return d.id


def _row(delivery_id):
    db.session.expire_all()
    return db.session.get(WebhookDelivery, delivery_id)


def _pass(status=204, text="", error=None, **kwargs):
    """One dispatcher pass without a network. Returns (delivery ids posted, counters)."""
    posted = []

    def post(url, **request):
        posted.append(request["headers"]["Speakr-Delivery-Id"])
        if error is not None:
            raise error
        return MagicMock(status_code=status, text=text)

    with patch.object(wd, "_http_post", side_effect=post), \
            patch.object(wd, "resolve_webhook_target", return_value=(None, ["203.0.113.7"])):
        counters = wd.run_dispatcher_pass(**kwargs)
    db.session.expire_all()
    return posted, counters


def _seconds_from_now(moment):
    return (moment - datetime.utcnow()).total_seconds()


# --- the outcome of one attempt ---------------------------------------------------

@pytest.mark.parametrize("status", [200, 299])
def test_every_2xx_answer_is_a_success(hooks, status):
    wh = hooks()
    wh.consecutive_failures = 4
    did = _delivery(wh.id)
    _pass(status=status, text="pong")
    row = _row(did)
    assert (row.status, row.attempt_count, row.response_status) == ("success", 1, status)
    assert row.response_body_preview == "pong"
    assert row.error_message is None
    assert row.next_retry_at is None
    assert abs(_seconds_from_now(row.delivered_at)) < 60
    hook = db.session.get(Webhook, wh.id)
    assert hook.consecutive_failures == 0
    assert abs(_seconds_from_now(hook.last_delivery_at)) < 60


def test_a_300_answer_is_a_failure_without_retry(hooks):
    wh = hooks()
    did = _delivery(wh.id)
    _pass(status=300, text="elsewhere")
    row = _row(did)
    assert (row.status, row.attempt_count, row.response_status) == ("permanent_failure", 1, 300)
    assert row.response_body_preview == "elsewhere"
    assert row.next_retry_at is None and row.delivered_at is None
    assert db.session.get(Webhook, wh.id).consecutive_failures == 1


@pytest.mark.parametrize("status,retried", [
    (None, True), (408, True), (429, True), (500, True), (599, True),
    (300, False), (399, False), (400, False), (499, False), (600, False)])
def test_which_answers_are_retried(status, retried):
    assert wd._is_retryable_status(status) is retried


@pytest.mark.parametrize("attempts_before,status,delay", [(0, 500, 30), (1, 503, 120), (2, 429, 600), (3, 408, 3600)])
def test_each_failed_attempt_waits_longer(hooks, attempts_before, status, delay):
    wh = hooks()
    did = _delivery(wh.id, status="failed" if attempts_before else "pending", attempt_count=attempts_before)
    _pass(status=status, text="later")
    row = _row(did)
    assert (row.status, row.attempt_count, row.response_status) == ("failed", attempts_before + 1, status)
    assert _seconds_from_now(row.next_retry_at) == pytest.approx(delay, abs=10)
    assert row.delivered_at is None
    # A failure that is retried does not count against the webhook
    assert db.session.get(Webhook, wh.id).consecutive_failures == 0


def test_the_schedule_outside_its_table():
    assert [wd._delay_for_attempt(n) for n in (-1, 0, 1, 5, 6, 7)] == [0, 0, 0, 3600, 3600, 3600]


def test_the_fifth_failed_attempt_is_the_last(hooks, monkeypatch):
    monkeypatch.delenv("WEBHOOK_MAX_ATTEMPTS", raising=False)
    wh = hooks()
    fourth = _delivery(wh.id, status="failed", attempt_count=3)
    fifth = _delivery(wh.id, status="failed", attempt_count=4)
    _pass(status=503)
    row = _row(fourth)
    assert (row.status, row.attempt_count) == ("failed", 4) and row.next_retry_at is not None
    row = _row(fifth)
    assert (row.status, row.attempt_count) == ("permanent_failure", 5) and row.next_retry_at is None


@pytest.mark.parametrize("limit,attempts_before,expected", [
    ("2", 0, "failed"), ("2", 1, "permanent_failure"), ("1", 0, "permanent_failure"), ("0", 0, "permanent_failure")])
def test_the_attempt_limit_is_read_from_the_environment(hooks, monkeypatch, limit, attempts_before, expected):
    monkeypatch.setenv("WEBHOOK_MAX_ATTEMPTS", limit)
    wh = hooks()
    did = _delivery(wh.id, status="failed" if attempts_before else "pending", attempt_count=attempts_before)
    _pass(status=503)
    assert _row(did).status == expected


def test_a_network_error_is_stored_and_retried(hooks):
    wh = hooks()
    did = _delivery(wh.id)
    _pass(error=requests.ConnectionError("connection refused by the receiver"))
    row = _row(did)
    assert (row.status, row.attempt_count, row.response_status) == ("failed", 1, None)
    assert row.error_message == "connection refused by the receiver"
    assert row.response_body_preview is None


@pytest.mark.parametrize("error,stored", [
    (wd._WebhookSSRFError("connection resolved to a blocked address (10.0.0.5)"),
     "blocked at delivery: connection resolved to a blocked address (10.0.0.5)"),
    (requests.ConnectionError("connection resolved to a blocked address (10.0.0.5)"),
     "blocked at delivery: connection resolved to a blocked address (10.0.0.5)"),
    (requests.ConnectionError("could not determine peer address: closed"),
     "blocked at delivery: could not determine peer address: closed"),
    (requests.ConnectionError("connection reached an unvalidated address (192.0.2.9)"),
     "blocked at delivery: connection reached an unvalidated address (192.0.2.9)"),
    (requests.ConnectionError("x" * 600), "x" * 500),
])
def test_the_delivery_log_names_a_blocked_connection(hooks, error, stored):
    wh = hooks()
    did = _delivery(wh.id)
    _pass(error=error)
    row = _row(did)
    assert row.error_message == stored
    assert (row.status, row.response_status) == ("failed", None)


# --- which deliveries are due --------------------------------------------------------

def test_a_failed_delivery_is_sent_again_only_when_its_time_has_come(hooks):
    wh = hooks()
    soon = datetime.utcnow() + timedelta(hours=1)
    due = _delivery(wh.id, status="failed", attempt_count=1, due=OLD)
    waiting = _delivery(wh.id, status="failed", attempt_count=1, due=soon)
    never_scheduled = _delivery(wh.id, status="failed", attempt_count=1, due=None)
    ended = [_delivery(wh.id, status=state, attempt_count=1, due=OLD) for state in ("success", "permanent_failure")]
    posted, _ = _pass(status=204)
    mine = {db.session.get(WebhookDelivery, i).event_id: i for i in [due, waiting, never_scheduled] + ended}
    assert sorted(mine[e] for e in posted if e in mine) == sorted([due, never_scheduled])
    assert (_row(due).status, _row(due).attempt_count) == ("success", 2)
    assert (_row(waiting).status, _row(waiting).attempt_count) == ("failed", 1)
    assert [_row(i).status for i in ended] == ["success", "permanent_failure"]
    assert [_row(i).attempt_count for i in ended] == [1, 1]


def test_the_counters_name_every_outcome(hooks):
    wh = hooks()
    _delivery(wh.id)
    _, counters = _pass(status=204, limit=1)
    assert counters == {"attempted": 1, "success": 1, "failed": 0, "permanent_failure": 0}


# --- the switch ------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["false", "FALSE"])
def test_the_global_switch_queues_nothing_and_sends_nothing(hooks, monkeypatch, value):
    wh = hooks()
    did = _delivery(wh.id)
    monkeypatch.setenv("WEBHOOK_GLOBAL_ENABLED", value)
    assert wd.emit_webhook_event(wh.user_id, "recording.created", {}) == 0
    posted, counters = _pass()
    assert posted == [] and counters == ZERO
    assert (_row(did).status, _row(did).attempt_count) == ("pending", 0)
    assert WebhookDelivery.query.filter_by(webhook_id=wh.id).count() == 1

    monkeypatch.setenv("WEBHOOK_GLOBAL_ENABLED", "true")
    assert wd.emit_webhook_event(wh.user_id, "recording.created", {}) == 1
    assert WebhookDelivery.query.filter_by(webhook_id=wh.id).count() == 2


def test_an_event_type_outside_the_vocabulary_is_dropped(hooks):
    wh = hooks()
    wh.events = json.dumps(["recording.exploded"])
    db.session.commit()
    assert wd.emit_webhook_event(wh.user_id, "recording.exploded", {}) == 0
    assert WebhookDelivery.query.filter_by(webhook_id=wh.id).count() == 0


@pytest.mark.parametrize("value,seconds", [("3", 3.0), ("0.5", 0.5), ("soon", 10.0)])
def test_the_socket_timeout_is_read_from_the_environment(monkeypatch, value, seconds):
    monkeypatch.setenv("WEBHOOK_DELIVERY_TIMEOUT_SECONDS", value)
    assert wd._delivery_timeout() == seconds


# --- automatic pause and its trial deliveries ---------------------------------------------

def test_the_delivery_that_pauses_a_webhook_waits_for_the_first_trial(hooks, monkeypatch):
    monkeypatch.setenv("WEBHOOK_AUTOPAUSE_FAILURES", "3")
    monkeypatch.setenv("WEBHOOK_TRIAL_INTERVAL_SECONDS", "900")
    below, at = hooks(), hooks()
    below.consecutive_failures, at.consecutive_failures = 1, 2
    kept = _delivery(below.id)
    crossing = _delivery(at.id)
    _pass(status=410)
    hook = db.session.get(Webhook, below.id)
    assert (hook.enabled, hook.auto_paused, hook.consecutive_failures) == (True, False, 2)
    assert (_row(kept).status, _row(kept).next_retry_at) == ("permanent_failure", None)
    hook = db.session.get(Webhook, at.id)
    assert (hook.enabled, hook.auto_paused, hook.consecutive_failures) == (False, True, 3)
    row = _row(crossing)
    assert (row.status, row.attempt_count) == ("failed", 1)
    assert _seconds_from_now(row.next_retry_at) == pytest.approx(900, abs=10)


def test_one_failure_pauses_when_the_threshold_is_one(hooks, monkeypatch):
    monkeypatch.setenv("WEBHOOK_AUTOPAUSE_FAILURES", "1")
    wh = hooks()
    _delivery(wh.id)
    _pass(status=410)
    hook = db.session.get(Webhook, wh.id)
    assert (hook.enabled, hook.auto_paused, hook.consecutive_failures) == (False, True, 1)


def test_a_paused_webhook_gets_one_trial_per_pass_and_the_rest_wait(hooks, monkeypatch):
    monkeypatch.setenv("WEBHOOK_TRIAL_INTERVAL_SECONDS", "900")
    wh = hooks(enabled=False, auto_paused=True, consecutive_failures=10)
    first = _delivery(wh.id, created_at=OLD)
    second = _delivery(wh.id, created_at=OLD + timedelta(seconds=1))
    third = _delivery(wh.id, created_at=OLD + timedelta(seconds=2))
    posted, _ = _pass(status=503)
    assert [e for e in posted if e == _row(first).event_id] == [_row(first).event_id]
    assert not {_row(second).event_id, _row(third).event_id} & set(posted)
    # The failed trial and the deliveries behind it wait one trial interval, not the retry delay
    row = _row(first)
    assert (row.status, row.attempt_count) == ("failed", 1)
    assert _seconds_from_now(row.next_retry_at) == pytest.approx(900, abs=10)
    for waiting in (second, third):
        row = _row(waiting)
        assert (row.status, row.attempt_count) == ("failed", 0)
        assert _seconds_from_now(row.next_retry_at) == pytest.approx(900, abs=10)
    hook = db.session.get(Webhook, wh.id)
    assert (hook.enabled, hook.auto_paused, hook.consecutive_failures) == (False, True, 10)


def test_the_trial_interval_is_one_hour_by_default(hooks, monkeypatch):
    monkeypatch.delenv("WEBHOOK_TRIAL_INTERVAL_SECONDS", raising=False)
    wh = hooks(enabled=False, auto_paused=True, consecutive_failures=10)
    did = _delivery(wh.id)
    _pass(status=503)
    assert _seconds_from_now(_row(did).next_retry_at) == pytest.approx(3600, abs=10)


def test_a_trial_interval_of_zero_sends_no_trial(hooks, monkeypatch):
    monkeypatch.setenv("WEBHOOK_TRIAL_INTERVAL_SECONDS", "0")
    wh = hooks(enabled=False, auto_paused=True, consecutive_failures=10)
    did = _delivery(wh.id)
    posted, _ = _pass(status=503)
    assert _row(did).event_id not in posted
    assert _row(did).attempt_count == 0


# --- a webhook that was switched off ---------------------------------------------------------

def test_a_delivery_of_a_disabled_webhook_is_abandoned(hooks):
    wh = hooks(enabled=False)
    did = _delivery(wh.id)
    event_id = _row(did).event_id
    # As the dispatcher thread runs a pass: in an application context of its own
    posted, counters = _pass(app=app, limit=1)
    assert event_id not in posted
    row = _row(did)
    assert (row.status, row.next_retry_at, row.attempt_count) == ("permanent_failure", None, 0)


def test_abandoned_deliveries_do_not_hold_up_the_deliveries_behind_them(hooks):
    off, on = hooks(enabled=False), hooks()
    for n in range(2):
        _delivery(off.id, created_at=OLD + timedelta(seconds=n))
    live = _delivery(on.id, created_at=OLD + timedelta(minutes=1))
    for _ in range(3):
        _pass(app=app, limit=2)
    assert (_row(live).status, _row(live).attempt_count) == ("success", 1)


# --- deliveries left half done by a dispatcher that stopped ---------------------------------------

def test_startup_reschedules_a_pending_delivery_that_was_already_attempted(hooks):
    wh = hooks()
    long_ago = datetime.utcnow() - timedelta(minutes=6)
    just_now = datetime.utcnow() - timedelta(minutes=4)
    later = datetime.utcnow() + timedelta(hours=2)
    stuck = _delivery(wh.id, created_at=long_ago, due=later, attempt_count=1)
    recent = _delivery(wh.id, created_at=just_now, due=later, attempt_count=1)
    not_attempted = _delivery(wh.id, created_at=long_ago, due=later, attempt_count=0)
    failed = _delivery(wh.id, created_at=long_ago, due=later, attempt_count=1, status="failed")

    assert wd._recover_stuck_pending_deliveries(app) >= 1

    assert abs(_seconds_from_now(_row(stuck).next_retry_at)) < 60
    for untouched in (recent, not_attempted, failed):
        assert _row(untouched).next_retry_at == later
    assert wd._recover_stuck_pending_deliveries(app, stale_after_seconds=180) >= 2
    assert abs(_seconds_from_now(_row(recent).next_retry_at)) < 60


# --- repeated recording.updated events -----------------------------------------------------------

def _update(wh, recording_id, fields, note):
    return wd.enqueue_event(db.session, wh.user_id, "recording.updated",
                            {"recording_id": recording_id, "fields_changed": fields, "note": note})


def _updates(wh):
    db.session.rollback()
    db.session.expire_all()
    rows = WebhookDelivery.query.filter_by(webhook_id=wh.id).order_by(WebhookDelivery.id).all()
    return [json.loads(row.payload)["data"] for row in rows]


def test_a_repeated_update_replaces_the_waiting_one_with_the_newest_data(hooks):
    wh = hooks(events=("recording.updated",))
    rid = 900000000 + wh.id
    assert _update(wh, rid, ["notes", "title"], "first") == 1
    assert _update(wh, rid, ["title", "notes"], "second") == 1
    data = _updates(wh)
    assert [(d["recording_id"], d["note"]) for d in data] == [(rid, "second")]
    assert data[0]["fields_changed"] == ["title", "notes"]


def test_updates_of_another_recording_or_of_other_fields_are_not_merged(hooks):
    wh = hooks(events=("recording.updated",))
    rid = 900000000 + wh.id
    _update(wh, rid, ["title"], "title of the first")
    _update(wh, rid + 1, ["title"], "title of the second")
    _update(wh, rid, ["notes"], "notes of the first")
    assert [(d["recording_id"], d["note"]) for d in _updates(wh)] == [
        (rid, "title of the first"), (rid + 1, "title of the second"), (rid, "notes of the first")]


# --- the request -----------------------------------------------------------------------------------

@pytest.mark.parametrize("attempts_before,attempt", [(0, "1"), (2, "3")])
def test_the_headers_of_a_delivery(hooks, attempts_before, attempt):
    wh = hooks()
    body = '{"id":"é","data":{}}'
    did = _delivery(wh.id, attempt_count=attempts_before)
    row = _row(did)
    row.payload = body
    db.session.commit()
    sent = {}

    def post(url, **request):
        sent.update(request, url=url)
        return MagicMock(status_code=200, text="ok")

    with patch.object(wd, "_http_post", side_effect=post), \
            patch.object(wd, "resolve_webhook_target", return_value=(None, ["203.0.113.7"])), \
            patch("time.time", return_value=1900000000):
        assert wd._post_delivery(row, db.session.get(Webhook, wh.id)) == (200, "ok", None)

    wire = body.encode("utf-8")
    assert sent["url"] == "https://hooks.example.test/in"
    assert sent["data"] == wire
    assert sent["pinned_ips"] == ["203.0.113.7"]
    headers = dict(sent["headers"])
    stamp = headers.pop("Speakr-Timestamp")
    assert stamp.endswith("Z") and abs(_seconds_from_now(datetime.fromisoformat(stamp[:-1]))) < 60
    assert headers == {
        "Content-Type": "application/json",
        "User-Agent": "Speakr-Webhook/1.0",
        "Speakr-Signature": wd.sign_payload("s" * 40, wire),
        "Speakr-Signature-V2": f"t=1900000000,v1={wd.sign_payload_v2('s' * 40, 1900000000, wire)}",
        "Speakr-Attempt": attempt,
        "Speakr-Delivery-Id": row.event_id,
        "Speakr-Event": "recording.created",
    }


def test_the_envelope_of_an_event(hooks):
    wh = hooks()
    assert wd.emit_webhook_event(wh.user_id, "recording.created", {"title": "Café ☕"}) == 1
    row = WebhookDelivery.query.filter_by(webhook_id=wh.id).one()
    # Text outside ASCII is sent as it is, not as escapes
    assert '"title":"Café ☕"' in row.payload
    envelope = json.loads(row.payload)
    assert set(envelope) == {"id", "type", "timestamp", "occurred_at", "user_id", "data"}
    assert envelope["id"] == row.event_id
    assert (envelope["type"], envelope["user_id"], envelope["data"]) == ("recording.created", wh.user_id,
                                                                         {"title": "Café ☕"})
    assert envelope["timestamp"] == envelope["occurred_at"]
    assert envelope["timestamp"].endswith("Z")
    assert abs(_seconds_from_now(datetime.fromisoformat(envelope["timestamp"][:-1]))) < 60
    assert (row.status, row.attempt_count) == ("pending", 0)
    assert abs(_seconds_from_now(row.next_retry_at)) < 60


# --- the data of recording events ------------------------------------------------------------------------

ALL_EVENTS = ("recording.created", "recording.deleted", "recording.summary.completed", "recording.summary.failed")


def _data(wh):
    db.session.rollback()
    db.session.expire_all()
    rows = WebhookDelivery.query.filter_by(webhook_id=wh.id).order_by(WebhookDelivery.id).all()
    return [(row.event_type, json.loads(row.payload)["data"]) for row in rows]


def test_a_recording_event_gets_the_time_of_the_last_change_and_the_references(hooks):
    wh = hooks(events=ALL_EVENTS)
    rec = hooks.recording(wh)
    stamp = rec.updated_at_z()
    assert stamp
    wd.emit_webhook_event(wh.user_id, "recording.created", {"recording_id": rec.id})
    wd.emit_webhook_event(wh.user_id, "recording.created",
                          {"recording_id": rec.id, "updated_at": "given", "external_refs": ["given"]})
    wd.emit_webhook_event(wh.user_id, "recording.deleted", {"recording_id": rec.id})
    assert _data(wh) == [
        ("recording.created", {"recording_id": rec.id, "updated_at": stamp, "external_refs": []}),
        ("recording.created", {"recording_id": rec.id, "updated_at": "given", "external_refs": ["given"]}),
        # A deleted recording has no references left to report
        ("recording.deleted", {"recording_id": rec.id, "updated_at": stamp}),
    ]


def test_the_data_of_recording_created(hooks):
    wh = hooks(events=ALL_EVENTS)
    rec = hooks.recording(wh)
    wd.emit_recording_created(rec)
    assert _data(wh) == [("recording.created", {
        "recording_id": rec.id, "title": "Board call", "file_size": 2048, "original_filename": "board.wav",
        "updated_at": rec.updated_at_z(), "external_refs": []})]


def test_the_data_of_a_summary_result(hooks):
    wh = hooks(events=ALL_EVENTS)
    rec = hooks.recording(wh, transcription_language="de", audio_duration_seconds=61.5,
                          transcription_duration_seconds=12, summarization_duration_seconds=4)
    bare = hooks.recording(wh)
    wd.emit_summary_result(rec, True)
    wd.emit_summary_result(bare, True)
    wd.emit_summary_result(rec, False, "e" * 600)
    wd.emit_summary_result(rec, False)
    added = {"updated_at": rec.updated_at_z(), "external_refs": []}
    assert _data(wh) == [
        ("recording.summary.completed", {
            "recording_id": rec.id, "title": "Board call", "language": "de", "audio_duration_seconds": 61.5,
            "transcription_duration_seconds": 12, "summarization_duration_seconds": 4, **added}),
        # Values that are not known are left out, not sent as null
        ("recording.summary.completed", {"recording_id": bare.id, "title": "Board call",
                                         "updated_at": bare.updated_at_z(), "external_refs": []}),
        ("recording.summary.failed", {"recording_id": rec.id, "title": "Board call", "error": "e" * 500, **added}),
        ("recording.summary.failed", {"recording_id": rec.id, "title": "Board call", "error": "", **added}),
    ]


# --- recordings shared with another user ------------------------------------------------------------------

def _shared(hooks, status, share=True):
    owner, guest = hooks(events=ALL_EVENTS), hooks(events=ALL_EVENTS, include_shared=True)
    rec = hooks.recording(owner)
    rec.status = status
    if share:
        db.session.add(InternalShare(recording_id=rec.id, owner_id=owner.user_id, shared_with_user_id=guest.user_id))
    db.session.commit()
    with patch("src.app.ENABLE_INTERNAL_SHARING", True):
        written = wd.emit_webhook_event(owner.user_id, "recording.summary.failed", {"recording_id": rec.id})
    return owner, guest, written


@pytest.mark.parametrize("status", ["PROCESSING", "SUMMARIZING", "FAILED"])
def test_a_recipient_does_not_hear_of_a_shared_recording_before_it_is_completed(hooks, status):
    owner, guest, written = _shared(hooks, status)
    assert written == 1
    assert len(_data(owner)) == 1 and _data(guest) == []


def test_a_completed_recording_shared_with_nobody_reaches_its_owner(hooks):
    owner, guest, written = _shared(hooks, "COMPLETED", share=False)
    assert written == 1
    assert len(_data(owner)) == 1 and _data(guest) == []


# --- the socket of a pinned connection -------------------------------------------------------------------

class _FakeSocket:
    def __init__(self, family, kind, refuse=False):
        self.family, self.kind, self.refuse, self.calls = family, kind, refuse, []

    def setsockopt(self, *option):
        self.calls.append(("option", option))

    def settimeout(self, seconds):
        self.calls.append(("timeout", seconds))

    def bind(self, address):
        self.calls.append(("bind", address))

    def connect(self, address):
        self.calls.append(("connect", address))
        if self.refuse:
            raise ConnectionRefusedError("refused")

    def close(self):
        self.calls.append(("close",))


@pytest.mark.parametrize("ip,family", [("203.0.113.7", socket.AF_INET), ("2001:db8::7", socket.AF_INET6)])
def test_a_pinned_socket_connects_to_the_literal_address_with_the_timeout(ip, family):
    option = (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    with patch("socket.socket", _FakeSocket), \
            patch("socket.getaddrinfo", side_effect=AssertionError("resolved")):
        sock = wd._open_pinned_socket(ip, 8443, 3.5, source_address=("192.0.2.1", 0), socket_options=[option])
        untimed = wd._open_pinned_socket(ip, 8443, None)
    assert (sock.family, sock.kind) == (family, socket.SOCK_STREAM)
    assert sock.calls == [("option", option), ("timeout", 3.5), ("bind", ("192.0.2.1", 0)), ("connect", (ip, 8443))]
    assert untimed.calls == [("connect", (ip, 8443))]


def test_a_pinned_socket_that_cannot_connect_is_closed():
    made = []

    def refusing(family, kind):
        made.append(_FakeSocket(family, kind, refuse=True))
        return made[-1]

    with patch("socket.socket", refusing), pytest.raises(ConnectionRefusedError):
        wd._open_pinned_socket("203.0.113.7", 443, 3.5)
    assert made[0].calls == [("timeout", 3.5), ("connect", ("203.0.113.7", 443)), ("close",)]


# --- URL checks that need no lookup ---------------------------------------------------------------------

@pytest.mark.parametrize("url,code", [
    ("", "url_required"), (None, "url_required"),
    ("ftp://example.com/hook", "webhook_url_bad_scheme"), ("example.com/hook", "webhook_url_bad_scheme"),
    ("http://example.com/hook", "webhook_url_http_not_allowed"),
    ("https:///hook", "webhook_url_missing_host"),
])
def test_a_url_refused_before_any_lookup(url, code):
    with patch("socket.getaddrinfo", side_effect=AssertionError("resolved")):
        assert wd.resolve_webhook_target(url) == ((code, {}), [])


def test_a_name_that_does_not_resolve_is_reported_with_its_host():
    with patch("socket.getaddrinfo", side_effect=socket.gaierror("no such host")):
        assert wd.resolve_webhook_target("https://Missing.Example.test/x") == (
            ("webhook_dns_failed", {"host": "missing.example.test"}), [])


@pytest.mark.parametrize("address,blocked", [
    # IPv6 site-local (fec0::/10): private by its own rule only, no other check names it
    ("fec0::1", True), ("feff::1", True), ("2606:4700::1111", False), ("93.184.216.34", False),
    ("not an address", True)])
def test_site_local_ipv6_addresses_are_blocked(address, blocked):
    assert wd._is_blocked_ip(address) is blocked


@pytest.mark.parametrize("address", [
    "100.64.0.1", "100.100.100.200", "100.127.255.254",        # shared range: carrier NAT, Alibaba metadata, Tailscale
    "::ffff:100.100.100.200", "::ffff:10.0.0.5", "192.0.0.192", "198.18.0.1"])
def test_every_address_outside_the_public_internet_is_blocked(address):
    assert wd._is_blocked_ip(address) is True
    host = f"[{address}]" if ":" in address else address
    assert wd.is_url_safe_for_webhook(f"https://{host}/hook")[0] is False


@pytest.mark.parametrize("address", ["100.63.255.255", "100.128.0.1", "::ffff:8.8.8.8", "8.8.8.8"])
def test_public_addresses_next_to_a_blocked_range_are_allowed(address):
    assert wd._is_blocked_ip(address) is False


@pytest.mark.parametrize("address", [
    "2002:7f00:1::", "2002:c0a8:101::1", "2002:a9fe:a9fe::",  # 6to4 of 127.0.0.1, 192.168.1.1, 169.254.169.254
    "2001:0:4136:e378:8000:63bf:3fff:fdd2",                    # Teredo
    "64:ff9b::a9fe:a9fe", "64:ff9b:1::7f00:1"])                # NAT64
def test_addresses_that_tunnel_to_an_ipv4_host_are_blocked_on_every_python(address):
    """Older Python versions do not count 2002::/16 as private, so the check
    must not rest on is_private (GHSA-qgv9-7c2w-4cpj)."""
    import ipaddress
    from unittest.mock import PropertyMock
    with patch.object(ipaddress.IPv6Address, "is_private", new_callable=PropertyMock, return_value=False):
        assert wd._is_blocked_ip(address) is True
        assert wd._is_blocked_ip("2606:4700::1111") is False
        ok, _ = wd.is_url_safe_for_webhook(f"https://[{address}]/hook")
    assert ok is False


@pytest.mark.parametrize("host,normal", [("[2001:db8::1]", "2001:db8::1"), ("Example.COM.", "example.com"),
                                         ("example.com", "example.com"), (None, "")])
def test_the_host_of_a_connection_is_compared_in_one_form(host, normal):
    assert wd._normalize_host(host) == normal


class _Socket:
    def __init__(self, peer):
        self.peer, self.closed = peer, False

    def getpeername(self):
        return (self.peer, 443)

    def close(self):
        self.closed = True


@pytest.mark.parametrize("connection,base", [(wd._GuardedHTTPConnection, HTTPConnection),
                                             (wd._GuardedHTTPSConnection, HTTPSConnection)])
@pytest.mark.parametrize("peer,refused", [("127.0.0.1", True), ("169.254.169.254", True), ("10.1.2.3", True),
                                          ("203.0.113.7", True), ("93.184.216.34", False)])
def test_a_connection_is_dropped_when_its_peer_is_a_blocked_address(connection, base, peer, refused):
    """The check after connect, for http and https: nothing is sent to a private peer."""
    sock = _Socket(peer)

    def connect(self):
        self.sock = sock

    conn = connection("hooks.example.test", 443)
    with patch.object(base, "connect", connect):
        if refused:
            with pytest.raises(wd._WebhookSSRFError, match="blocked address"):
                conn.connect()
            assert sock.closed
        else:
            conn.connect()
            assert conn.sock is sock and not sock.closed



# --- the sockets a delivery deadline closes ---------------------------------------------------------------

PINS = {"hooks.example.test": ["93.184.216.34", "93.184.216.35"]}


def _pinned(connection):
    return type("Pinned", (connection,), {"_ssrf_pins": PINS})("hooks.example.test", 443, timeout=3.5)


class _OpenSocket(_Socket):
    def __init__(self, peer="93.184.216.34"):
        super().__init__(peer)
        self.shut = []

    def shutdown(self, how):
        self.shut.append(how)


def _wait_for(deadline):
    end = time.monotonic() + 5
    while not deadline.expired and time.monotonic() < end:
        time.sleep(0.01)
    assert deadline.expired


@pytest.mark.parametrize("connection", [wd._GuardedHTTPConnection, wd._GuardedHTTPSConnection])
def test_a_socket_that_is_still_connecting_is_shut_down_when_the_deadline_runs_out(connection):
    """The plain socket, before urllib3 has it: a TLS handshake that stalls ends at the deadline."""
    sock = _OpenSocket()
    with patch.object(wd, "_open_pinned_socket", return_value=sock), wd._Deadline(0) as deadline:
        assert _pinned(connection)._new_conn() is sock
        _wait_for(deadline)
    assert sock.shut == [socket.SHUT_RDWR]


@pytest.mark.parametrize("connection,base", [(wd._GuardedHTTPConnection, HTTPConnection),
                                             (wd._GuardedHTTPSConnection, HTTPSConnection)])
def test_the_socket_of_an_open_connection_is_shut_down_when_the_deadline_runs_out(connection, base):
    """The socket urllib3 reads from, which for https is the TLS socket and not the one opened first."""
    sock = _OpenSocket()

    def connect(self):
        self.sock = sock

    with patch.object(base, "connect", connect), wd._Deadline(0) as deadline:
        _pinned(connection).connect()
        _wait_for(deadline)
    assert sock.shut == [socket.SHUT_RDWR]
    assert not sock.closed


def test_a_socket_opened_after_a_delivery_that_ran_out_of_time_is_left_open():
    with wd._Deadline(0) as deadline:
        _wait_for(deadline)
    sock = _OpenSocket()
    with patch.object(wd, "_open_pinned_socket", return_value=sock):
        assert _pinned(wd._GuardedHTTPConnection)._new_conn() is sock
    assert sock.shut == []


def test_a_delivery_that_ended_in_time_leaves_no_timer_running():
    before = set(threading.enumerate())
    with wd._Deadline(60):
        pass
    left = [thread for thread in threading.enumerate() if thread not in before]
    for thread in left:
        thread.join(3)
    assert [thread for thread in left if thread.is_alive()] == []


# --- a host whose validated addresses all fail -------------------------------------------------------------

@pytest.mark.parametrize("failures,error", [
    ([ConnectionRefusedError("refused"), socket.timeout("timed out")], ConnectTimeoutError),
    ([socket.timeout("timed out"), ConnectionRefusedError("refused")], NewConnectionError),
])
def test_a_host_whose_addresses_all_fail_ends_with_the_error_of_the_last_one(failures, error):
    """A network error of urllib3, which the dispatcher stores and retries; never a connection without a socket."""
    conn = _pinned(wd._GuardedHTTPSConnection)
    with patch.object(wd, "_open_pinned_socket", side_effect=failures) as opened, pytest.raises(error) as raised:
        conn._new_conn()
    assert [call.args[0] for call in opened.call_args_list] == PINS["hooks.example.test"]
    assert type(raised.value) is error
    assert "93.184.216.35" in str(raised.value)


# --- events that are not about a recording --------------------------------------------------------------------

def test_a_recipient_of_a_shared_recording_does_not_hear_of_the_meeting_bot_that_made_it(hooks):
    events = ("meeting_bot.ended", "recording.created")
    owner, guest = hooks(events=events), hooks(events=events, include_shared=True)
    rec = hooks.recording(owner)
    db.session.add(InternalShare(recording_id=rec.id, owner_id=owner.user_id, shared_with_user_id=guest.user_id))
    db.session.commit()
    with patch("src.app.ENABLE_INTERNAL_SHARING", True):
        bot = wd.emit_webhook_event(owner.user_id, "meeting_bot.ended", {"bot_id": 7, "recording_id": rec.id})
        shared = wd.emit_webhook_event(owner.user_id, "recording.created", {"recording_id": rec.id})
    assert (bot, shared) == (1, 2)
    assert [event for event, _ in _data(owner)] == ["meeting_bot.ended", "recording.created"]
    assert [event for event, _ in _data(guest)] == ["recording.created"]


# --- pruning ---------------------------------------------------------------------------------------------

def test_a_retention_of_one_day_removes_older_records_for_good(hooks):
    wh = hooks()
    now = datetime.utcnow()
    old = _delivery(wh.id, created_at=now - timedelta(days=1, minutes=5))
    young = _delivery(wh.id, created_at=now - timedelta(hours=23))
    with patch.object(wd, "delivery_retention_days", return_value=1):
        assert wd.prune_deliveries(now=now) >= 1
    # Committed: a rollback does not bring the record back
    db.session.rollback()
    db.session.expire_all()
    remaining = [i for (i,) in db.session.query(WebhookDelivery.id).filter_by(webhook_id=wh.id)]
    assert remaining == [young]
