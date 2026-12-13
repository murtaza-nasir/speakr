"""What event extraction stores from the reply of the language model, and what
it tells the model (src/tasks/processing.py, extract_events_from_transcript).

Covered here, with the model replaced at the completion call and rows read
back: a second extraction replaces the events of the recording and of no
other, the date forms a model writes (ISO, with a zone, free text), an event
whose start cannot be read is left out while the others are stored, an end
that cannot be read, a reply that is a bare list, a reply that is no JSON,
the field limits and defaults of a stored event, the webhook after a stored
event, and the reference date, the owner's details and the language the
prompt has.

Other files cover the switch per user and the plain case
(test_cov_processing.py), the wall-clock rule (test_api_v1_events.py), the
source text with and without a summary (test_events_without_summary.py) and
the local dates of the prompt (test_local_dates_in_text.py).

SHARED-DB: users, recordings, events, webhooks and deliveries made here are
removed afterwards.
"""

import json
import uuid
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import src.tasks.processing as proc
from src.app import app, db
from src.models import Event, Recording, User, Webhook, WebhookDelivery

from tests.support import make_user


@pytest.fixture
def made():
    """extract(reply, ...): run the extraction for a new recording with the
    model answering ``reply``; returns the recording id and the messages sent."""
    users, recordings = [], []
    with app.app_context():
        def recording(owner=None, **fields):
            if owner is None:
                owner = make_user("evp", extract_events=True)
                users.append(owner.id)
            fields.setdefault("title", "Weekly sync")
            rec = Recording(user_id=owner.id, status="COMPLETED", original_filename="sync.wav", **fields)
            db.session.add(rec)
            db.session.commit()
            recordings.append(rec.id)
            return rec

        def extract(reply, rec=None, summary="We meet again.", transcript="Ana: let us meet again."):
            rec = rec or recording()
            rec_id = rec.id
            sent = []

            def completion(messages, **options):
                sent.append(dict(messages=messages, **options))
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                    content=reply if isinstance(reply, str) else json.dumps(reply), reasoning=None))])

            with patch.object(proc, "call_llm_completion", side_effect=completion):
                proc.extract_events_from_transcript(rec_id, transcript, summary)
            db.session.rollback()
            db.session.expire_all()
            return rec_id, sent

        yield SimpleNamespace(recording=recording, extract=extract, users=users)

        db.session.rollback()
        if recordings:
            Event.query.filter(Event.recording_id.in_(recordings)).delete(synchronize_session=False)
            Recording.query.filter(Recording.id.in_(recordings)).delete(synchronize_session=False)
        if users:
            hooks = [w.id for w in Webhook.query.filter(Webhook.user_id.in_(users)).all()]
            if hooks:
                WebhookDelivery.query.filter(WebhookDelivery.webhook_id.in_(hooks)).delete(synchronize_session=False)
                Webhook.query.filter(Webhook.id.in_(hooks)).delete(synchronize_session=False)
            User.query.filter(User.id.in_(users)).delete(synchronize_session=False)
        db.session.commit()


def events_of(recording_id):
    return Event.query.filter_by(recording_id=recording_id).order_by(Event.id).all()


def event(title="Review", start="2026-03-10T14:00:00", **fields):
    return {"title": title, "start_datetime": start, **fields}


# --------------------------------------------------------------------------- #
# What is stored
# --------------------------------------------------------------------------- #

def test_a_second_extraction_replaces_the_events_of_this_recording_only(made):
    first, _ = made.extract({"events": [event("Old plan"), event("Older plan")]})
    other, _ = made.extract({"events": [event("Another recording")]})

    with patch.object(proc, "call_llm_completion", return_value=SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=json.dumps({"events": [event("New plan")]}), reasoning=None))])):
        proc.extract_events_from_transcript(first, "Ana: new plan.", "A new plan.")
    db.session.rollback()
    db.session.expire_all()

    assert [e.title for e in events_of(first)] == ["New plan"]
    assert [e.title for e in events_of(other)] == ["Another recording"]


@pytest.mark.parametrize("start,end,stored_start,stored_end", [
    ("2026-03-10T14:00:00", "2026-03-10T15:30:00", datetime(2026, 3, 10, 14, 0), datetime(2026, 3, 10, 15, 30)),
    ("2026-03-10T14:00:00Z", None, datetime(2026, 3, 10, 14, 0), None),
    ("March 10, 2026 2:00 PM", "March 10, 2026 3:30 PM", datetime(2026, 3, 10, 14, 0), datetime(2026, 3, 10, 15, 30)),
    ("10 Mar 2026 14:00 +0900", "", datetime(2026, 3, 10, 14, 0), None),
    ("2026-03-10T14:00:00", "after lunch, probably", datetime(2026, 3, 10, 14, 0), None),
])
def test_the_date_forms_a_model_writes_are_stored_as_the_wall_clock_time(made, start, end, stored_start, stored_end):
    rec_id, _ = made.extract({"events": [event(start=start, end_datetime=end)]})
    [stored] = events_of(rec_id)
    assert (stored.start_datetime, stored.end_datetime) == (stored_start, stored_end)


def test_an_event_whose_start_cannot_be_read_is_left_out_and_the_others_are_stored(made):
    rec_id, _ = made.extract({"events": [
        event("Before"), event("No date", start="some time next week"), event("Null date", start=None),
        "not an event", event("After", start="2026-03-12T09:00:00")]})
    assert [(e.title, e.start_datetime) for e in events_of(rec_id)] == [
        ("Before", datetime(2026, 3, 10, 14, 0)), ("After", datetime(2026, 3, 12, 9, 0))]


def test_a_reply_that_is_a_bare_list_is_read_as_the_events(made):
    rec_id, _ = made.extract([event("First"), event("Second")])
    assert [e.title for e in events_of(rec_id)] == ["First", "Second"]


@pytest.mark.parametrize("reply", ["Sorry, I found nothing to schedule.", '{"meetings": []}', '"events"', ""])
def test_a_reply_without_events_stores_nothing_and_fires_no_webhook(made, reply):
    rec = made.recording()
    hook = Webhook(user_id=rec.user_id, name="evp", url="https://8.8.8.8/h",
                   events=json.dumps(["recording.events.extracted"]))
    db.session.add(hook)
    db.session.commit()
    hook_id = hook.id

    rec_id, sent = made.extract(reply, rec=rec)

    assert len(sent) == 1
    assert events_of(rec_id) == []
    assert WebhookDelivery.query.filter_by(webhook_id=hook_id).count() == 0


def test_a_stored_event_has_its_fields_within_the_column_limits_and_the_defaults(made):
    rec_id, _ = made.extract({"events": [
        event("T" * 250, description="Bring the numbers.", location="L" * 600,
              attendees=["Ana", "Ben"], reminder_minutes=45),
        event("Bare"),
    ]})
    full, bare = events_of(rec_id)
    assert (full.title, full.location) == ("T" * 200, "L" * 500)
    assert (full.description, json.loads(full.attendees), full.reminder_minutes) == (
        "Bring the numbers.", ["Ana", "Ben"], 45)
    assert (bare.title, bare.description, bare.location, bare.attendees, bare.reminder_minutes, bare.end_datetime) == (
        "Bare", "", None, None, 15, None)


def test_stored_events_are_announced_once_with_their_count(made):
    rec = made.recording(title="Planning")
    hook = Webhook(user_id=rec.user_id, name="evp", url="https://8.8.8.8/h",
                   events=json.dumps(["recording.events.extracted"]))
    db.session.add(hook)
    db.session.commit()
    hook_id = hook.id

    rec_id, _ = made.extract({"events": [event("One"), event("Two"), event("Lost", start="never")]}, rec=rec)

    [delivery] = WebhookDelivery.query.filter_by(webhook_id=hook_id).all()
    envelope = json.loads(delivery.payload)
    assert (delivery.event_type, envelope["type"]) == ("recording.events.extracted",) * 2
    assert (envelope["data"]["recording_id"], envelope["data"]["events_count"]) == (rec_id, 2)


@pytest.mark.xfail(strict=True, reason="an event without a start_datetime key is added with a NULL start; the flush "
                                       "fails and every event of the reply is lost, after the earlier events of "
                                       "the recording were already deleted")
def test_an_event_without_a_start_does_not_cost_the_other_events(made):
    rec_id, _ = made.extract({"events": [event("Kept"), {"title": "No start at all"}]})
    assert [e.title for e in events_of(rec_id)] == ["Kept"]


@pytest.mark.xfail(strict=True, reason="a null title raises TypeError on the slice and the event is dropped; the "
                                       "'Untitled Event' fallback applies only when the key is absent")
def test_an_event_with_a_null_title_is_stored_untitled(made):
    rec_id, _ = made.extract({"events": [{"title": None, "start_datetime": "2026-03-10T14:00:00"}]})
    assert [e.title for e in events_of(rec_id)] == ["Untitled Event"]


# --------------------------------------------------------------------------- #
# What the model is told
# --------------------------------------------------------------------------- #

def _prompt(sent):
    [call] = sent
    system, user = call["messages"]
    assert (system["role"], user["role"]) == ("system", "user")
    return system["content"], user["content"], call


def test_relative_dates_are_counted_from_the_meeting_date_when_there_is_one(made):
    rec = made.recording(meeting_date=datetime(2026, 2, 3, 15, 0), participants="Ana, Ben")
    _, sent = made.extract({"events": []}, rec=rec)
    _, prompt, call = _prompt(sent)
    assert "**MEETING DATE (use this for relative date calculations): Tuesday, February 03, 2026**" in prompt
    assert "REFERENCE DATE" not in prompt
    assert "Participants in the meeting: Ana, Ben" in prompt
    assert (call["response_format"], call["operation_type"], call["user_id"]) == (
        {"type": "json_object"}, "event_extraction", rec.user_id)


def test_without_a_meeting_date_the_upload_date_is_the_reference(made):
    rec = made.recording(created_at=datetime(2026, 2, 5, 15, 0))
    _, sent = made.extract({"events": []}, rec=rec)
    _, prompt, _ = _prompt(sent)
    assert "**REFERENCE DATE (use this for relative date calculations): Thursday, February 05, 2026**" in prompt
    assert "MEETING DATE (use this" not in prompt
    assert "This meeting happened" not in prompt
    assert "Participants in the meeting" not in prompt


def test_the_prompt_has_the_owners_details_and_language_only_when_they_are_set(made):
    plain = made.recording()
    owner = make_user("evp", extract_events=True, name="Dana Lee", job_title="Controller", company="Acme",
                      output_language="German")
    made.users.append(owner.id)
    detailed = made.recording(owner=owner)

    _, sent_plain = made.extract({"events": []}, rec=plain)
    _, sent_detailed = made.extract({"events": []}, rec=detailed)

    system, prompt, _ = _prompt(sent_plain)
    assert "User information" not in prompt and "LANGUAGE REQUIREMENT" not in prompt
    assert "Language Requirement" not in system
    system, prompt, _ = _prompt(sent_detailed)
    assert "User information: User's name: Dana Lee, Job title: Controller, Company: Acme" in prompt
    assert "You MUST generate ALL event titles and descriptions in German" in prompt
    assert "You MUST generate ALL event titles, descriptions, and locations in German" in system
