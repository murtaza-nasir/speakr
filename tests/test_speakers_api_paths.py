"""Refusals and answers of the speaker routes (src/api/speakers.py).

Covered here, through the routes and on rows:
a second POST of a known name (counted as a use, no second profile), the
routes that take a speaker id refusing a speaker of another user, a rename to
a name already held, deletion of one profile with its snippets, the snippet
and recording lists of a speaker, the refusals of the snippet audio route
(no access, audio deleted, file missing, bad range), the cut of a snippet and
its five second cap, the snippet file being removed after a failed
extraction, and the checks of a merge request.

The cascade of a rename and the merge itself are in
test_speaker_merge_renames.py; the 416 of the snippet route is in
test_media_ranges.py.

SHARED-DB: users, recordings, speakers, snippets and voice samples made here
are removed afterwards.
"""

import io
import json
import os
import struct
import uuid
import wave
from datetime import datetime
from functools import partial

import pytest

import src.api.speakers as speakers_module
from src.app import app, db
from src.models import Recording, Speaker, SpeakerVoiceSample, User
from src.models.speaker_snippet import SpeakerSnippet
from src.utils.ffmpeg_utils import FFmpegError, FFmpegNotFoundError

from tests.support import LoginClient, login_client

app.config["WTF_CSRF_ENABLED"] = False

_client = partial(login_client, app, client_class=LoginClient)
GONE = 2_000_000_000


@pytest.fixture
def cast(tmp_path):
    with app.app_context():
        users = []
        for _ in range(2):
            s = uuid.uuid4().hex[:8]
            u = User(username=f"spp_{s}", email=f"spp_{s}@local.test", password="x")
            db.session.add(u)
            db.session.commit()
            users.append(u)
        ids = [u.id for u in users]

        def speaker(owner, name, **fields):
            sp = Speaker(name=name, user_id=owner.id, **fields)
            db.session.add(sp)
            db.session.commit()
            return sp

        def recording(owner, **fields):
            fields.setdefault("title", "r")
            r = Recording(user_id=owner.id, status="COMPLETED", original_filename="r.wav", **fields)
            db.session.add(r)
            db.session.commit()
            return r

        def snippet(sp, rec, index=0):
            db.session.add(SpeakerSnippet(speaker_id=sp.id, recording_id=rec.id, segment_index=index,
                                          text_snippet="hello"))
            db.session.commit()

        def wav(seconds=1):
            path = tmp_path / f"{uuid.uuid4().hex}.wav"
            with wave.open(str(path), "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(8000)
                out.writeframes(struct.pack("<h", 0) * 8000 * seconds)
            return str(path)

        yield dict(me=users[0], other=users[1], speaker=speaker, recording=recording, snippet=snippet, wav=wav)

        db.session.rollback()
        speaker_ids = [s.id for s in Speaker.query.filter(Speaker.user_id.in_(ids))]
        if speaker_ids:
            SpeakerSnippet.query.filter(SpeakerSnippet.speaker_id.in_(speaker_ids)).delete(synchronize_session=False)
        SpeakerVoiceSample.query.filter(SpeakerVoiceSample.user_id.in_(ids)).delete(synchronize_session=False)
        Speaker.query.filter(Speaker.user_id.in_(ids)).delete(synchronize_session=False)
        Recording.query.filter(Recording.user_id.in_(ids)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(ids)).delete(synchronize_session=False)
        db.session.commit()


def refused(resp):
    return resp.status_code, (resp.get_json() or {}).get("code")


def stored(speaker_id):
    db.session.expire_all()
    return db.session.get(Speaker, speaker_id)


# --------------------------------------------------------------------------- #
# Profiles
# --------------------------------------------------------------------------- #

def test_posting_a_known_name_counts_a_use_and_makes_no_second_profile(cast):
    known = cast["speaker"](cast["me"], "Ana", use_count=3, last_used=datetime(2020, 1, 1))
    resp = _client(cast["me"]).post("/speakers", json={"name": "Ana"})
    assert resp.status_code == 200
    assert (resp.get_json()["id"], resp.get_json()["use_count"]) == (known.id, 4)
    assert Speaker.query.filter_by(user_id=cast["me"].id, name="Ana").count() == 1
    row = stored(known.id)
    assert row.use_count == 4
    assert row.last_used > datetime(2020, 1, 1)


def test_the_same_name_of_another_user_is_a_separate_profile(cast):
    theirs = cast["speaker"](cast["other"], "Ana", use_count=3)
    resp = _client(cast["me"]).post("/speakers", json={"name": "Ana"})
    assert resp.status_code == 201
    assert resp.get_json()["id"] != theirs.id
    assert stored(theirs.id).use_count == 3


@pytest.mark.parametrize("method,path", [
    ("put", "/speakers/{id}"),
    ("delete", "/speakers/{id}"),
    ("get", "/speakers/{id}/snippets"),
    ("get", "/speakers/{id}/recordings"),
    ("post", "/speakers/{id}/clear_embeddings"),
])
def test_a_speaker_of_another_user_is_reported_as_not_found_and_left_as_it_was(cast, method, path):
    theirs = cast["speaker"](cast["other"], "Ana", average_embedding=b"\x01\x02", embedding_count=2)
    kwargs = {"json": {"name": "Renamed"}} if method in ("put", "post") else {}
    resp = getattr(_client(cast["me"]), method)(path.format(id=theirs.id), **kwargs)
    assert refused(resp) == (404, "speaker_not_found")
    row = stored(theirs.id)
    assert (row.name, row.average_embedding, row.embedding_count) == ("Ana", b"\x01\x02", 2)


def test_a_speaker_is_not_renamed_to_the_name_of_another_profile(cast):
    cast["speaker"](cast["me"], "Ana")
    ben = cast["speaker"](cast["me"], "Ben")
    client = _client(cast["me"])

    resp = client.put(f"/speakers/{ben.id}", json={"name": "Ana"})
    assert refused(resp) == (400, "speaker_name_exists")
    assert stored(ben.id).name == "Ben"
    # A name another user holds, and its own name, are no clash
    cast["speaker"](cast["other"], "Cleo")
    assert client.put(f"/speakers/{ben.id}", json={"name": "Ben"}).status_code == 200
    assert client.put(f"/speakers/{ben.id}", json={"name": "Cleo"}).status_code == 200
    assert stored(ben.id).name == "Cleo"


def test_deleting_a_speaker_removes_that_profile_and_its_snippets_only(cast):
    ana, ben = cast["speaker"](cast["me"], "Ana"), cast["speaker"](cast["me"], "Ben")
    rec = cast["recording"](cast["me"])
    cast["snippet"](ana, rec)
    cast["snippet"](ben, rec)
    ana_id, ben_id = ana.id, ben.id

    resp = _client(cast["me"]).delete(f"/speakers/{ana_id}")

    assert (resp.status_code, resp.get_json()) == (200, {"success": True})
    assert stored(ana_id) is None
    assert SpeakerSnippet.query.filter_by(speaker_id=ana_id).count() == 0
    assert stored(ben_id) is not None
    assert SpeakerSnippet.query.filter_by(speaker_id=ben_id).count() == 1


# --------------------------------------------------------------------------- #
# Snippets and recordings of a speaker
# --------------------------------------------------------------------------- #

def _transcript(*segments):
    return json.dumps([{"speaker": who, "sentence": text, "start_time": start, "end_time": end}
                       for who, text, start, end in segments])


def test_the_snippets_of_a_speaker_are_taken_from_the_recordings_that_name_the_speaker(cast):
    ana = cast["speaker"](cast["me"], "Ana")
    older = cast["recording"](cast["me"], title="Older", created_at=datetime(2026, 1, 1), transcription=_transcript(
        ("Ana", "Too short.", 0.0, 1.0), ("Ben", "Not Ana.", 1.0, 9.0), ("Ana", "A long remark by Ana.", 10.0, 16.5)))
    newer = cast["recording"](cast["me"], title="Newer", created_at=datetime(2026, 2, 1), transcription=_transcript(
        ("Ana", "A brief one.", 3.0, 5.5),))
    cast["recording"](cast["me"], title="Without Ana", created_at=datetime(2026, 3, 1),
                      transcription=_transcript(("Ben", "Only Ben speaks here.", 0.0, 8.0)))
    client = _client(cast["me"])

    body = client.get(f"/speakers/{ana.id}/snippets").get_json()

    assert (body["success"], body["speaker_id"], body["speaker_name"]) == (True, ana.id, "Ana")
    assert [(s["recording_id"], s["recording_title"], s["start_time"], s["duration"], s["text"])
            for s in body["snippets"]] == [
        (newer.id, "Newer", 3.0, 2.5, "A brief one."),
        (older.id, "Older", 10.0, 4.0, "A long remark by Ana."),
    ]
    limited = client.get(f"/speakers/{ana.id}/snippets?limit=1").get_json()
    assert [s["recording_id"] for s in limited["snippets"]] == [newer.id]
    unreadable = client.get(f"/speakers/{ana.id}/snippets?limit=many")  # the default of 5 applies
    assert unreadable.status_code == 200
    assert len(unreadable.get_json()["snippets"]) == 2


def test_the_recordings_of_a_speaker_are_listed_newest_first_with_their_snippet_counts(cast):
    ana, ben = cast["speaker"](cast["me"], "Ana"), cast["speaker"](cast["me"], "Ben")
    older = cast["recording"](cast["me"], title="Older", created_at=datetime(2026, 1, 1))
    newer = cast["recording"](cast["me"], title="Newer", created_at=datetime(2026, 2, 1))
    cast["snippet"](ana, older, 0)
    cast["snippet"](ana, older, 1)
    cast["snippet"](ana, newer, 0)
    cast["snippet"](ben, newer, 1)

    body = _client(cast["me"]).get(f"/speakers/{ana.id}/recordings").get_json()

    assert (body["success"], body["speaker_id"], body["speaker_name"]) == (True, ana.id, "Ana")
    assert body["recordings"] == [
        {"id": newer.id, "title": "Newer", "snippet_count": 1, "created_at": "2026-02-01T00:00:00"},
        {"id": older.id, "title": "Older", "snippet_count": 2, "created_at": "2026-01-01T00:00:00"},
    ]


# --------------------------------------------------------------------------- #
# Snippet audio
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("case,expected", [
    ("of_another_user", (404, "recording_not_found")),
    ("unknown", (404, "recording_not_found")),
    ("audio_deleted", (410, "audio_deleted")),
    ("file_missing", (404, "audio_file_not_found")),
    ("no_audio_path", (404, "audio_file_not_found")),
    ("bad_start", (400, "invalid_snippet_range")),
    ("bad_duration", (400, "invalid_snippet_range")),
])
def test_the_snippet_audio_route_refuses_what_it_cannot_serve(cast, tmp_path, case, expected):
    query = "start=0&duration=1"
    if case == "of_another_user":
        rec_id = cast["recording"](cast["other"], audio_path=cast["wav"]()).id
    elif case == "unknown":
        rec_id = GONE
    elif case == "audio_deleted":
        rec_id = cast["recording"](cast["me"], audio_path=cast["wav"](), audio_deleted_at=datetime(2026, 1, 1)).id
    elif case == "file_missing":
        rec_id = cast["recording"](cast["me"], audio_path=str(tmp_path / "absent.wav")).id
    elif case == "no_audio_path":
        rec_id = cast["recording"](cast["me"], audio_path=None).id
    else:
        rec_id = cast["recording"](cast["me"], audio_path=cast["wav"]()).id
        query = "start=soon&duration=1" if case == "bad_start" else "start=0&duration=long"
    resp = _client(cast["me"]).get(f"/speakers/snippet-audio/{rec_id}?{query}")
    assert refused(resp) == expected


@pytest.fixture
def extraction(monkeypatch):
    """The output paths the route asks ffmpeg to write; the extraction itself can be made to fail."""
    seen = {"paths": [], "calls": [], "error": None}
    real = speakers_module.extract_audio_segment

    def extract(source, output_path, start, duration):
        seen["paths"].append(output_path)
        seen["calls"].append((start, duration))
        if seen["error"]:
            raise seen["error"]
        return real(source, output_path, start, duration)

    monkeypatch.setattr(speakers_module, "extract_audio_segment", extract)
    return seen


def test_a_snippet_is_cut_from_the_recording_at_the_start_asked_and_capped_at_five_seconds(cast, extraction):
    rec = cast["recording"](cast["me"], audio_path=cast["wav"](seconds=8))

    resp = _client(cast["me"]).get(f"/speakers/snippet-audio/{rec.id}?start=1.5&duration=60")

    assert resp.status_code == 200
    assert resp.mimetype == "audio/wav"
    with wave.open(io.BytesIO(resp.data)) as snippet:
        assert snippet.getnframes() / snippet.getframerate() == pytest.approx(5.0, abs=0.1)
    assert extraction["calls"] == [(1.5, 5.0)]
    resp.close()
    assert not os.path.exists(extraction["paths"][0])


def test_a_part_of_a_snippet_is_served_for_a_range_and_no_snippet_file_is_left(cast, extraction):
    rec = cast["recording"](cast["me"], audio_path=cast["wav"](seconds=2))

    resp = _client(cast["me"]).get(f"/speakers/snippet-audio/{rec.id}?start=0&duration=1",
                                   headers={"Range": "bytes=0-9"})

    assert resp.status_code == 206
    assert resp.data == b"RIFF" + resp.data[4:] and len(resp.data) == 10
    resp.close()
    assert not os.path.exists(extraction["paths"][0])


@pytest.mark.parametrize("error,code", [
    (FFmpegError("could not cut"), "snippet_extraction_failed"),
    (FFmpegNotFoundError("no ffmpeg"), "ffmpeg_missing"),
])
def test_a_failed_extraction_is_reported_and_leaves_no_snippet_file(cast, extraction, error, code):
    rec = cast["recording"](cast["me"], audio_path=cast["wav"]())
    extraction["error"] = error

    resp = _client(cast["me"]).get(f"/speakers/snippet-audio/{rec.id}?start=0&duration=1")

    assert refused(resp) == (500, code)
    assert len(extraction["paths"]) == 1
    assert not os.path.exists(extraction["paths"][0])


# --------------------------------------------------------------------------- #
# Merge requests
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("body,code", [
    ({"source_ids": ["ben"]}, "target_id_required"),
    ({"target_id": "ana"}, "invalid_source_ids"),
    ({"target_id": "ana", "source_ids": []}, "invalid_source_ids"),
    ({"target_id": "ana", "source_ids": "ben"}, "invalid_source_ids"),
    ({"target_id": "ana", "source_ids": ["ana"]}, "duplicate_speaker_ids"),
    ({"target_id": "ana", "source_ids": ["ben", "ben"]}, "duplicate_speaker_ids"),
    ({"target_id": "ana", "source_ids": ["theirs"]}, "speakers_not_found_or_not_owned"),
    ({"target_id": "theirs", "source_ids": ["ben"]}, "speakers_not_found_or_not_owned"),
])
@pytest.mark.parametrize("preview", [False, True])
def test_a_merge_request_that_cannot_be_carried_out_is_refused_and_merges_nothing(cast, body, code, preview):
    ids = {"ana": cast["speaker"](cast["me"], "Ana").id, "ben": cast["speaker"](cast["me"], "Ben").id,
           "theirs": cast["speaker"](cast["other"], "Cleo").id}
    sent = {"preview": preview}
    if "target_id" in body:
        sent["target_id"] = ids[body["target_id"]]
    if "source_ids" in body:
        raw = body["source_ids"]
        sent["source_ids"] = [ids[k] for k in raw] if isinstance(raw, list) else str(ids[raw])

    resp = _client(cast["me"]).post("/speakers/merge", json=sent)

    assert refused(resp) == (400, code)
    assert {k: stored(v).name for k, v in ids.items()} == {"ana": "Ana", "ben": "Ben", "theirs": "Cleo"}
