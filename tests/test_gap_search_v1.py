"""Search answers that no test read (src/services/search_v1.py, GET /api/v1/search).

A mutation run found them: the score and the meeting date of a hit, a word
given twice, has_more at the last full page, the order of hits with one
score, the cap on the recordings read, the date bounds, the cut of a long
text, the fields of a semantic hit and its filters, and the switch that
turns semantic search on.

Every test searches for a word of its own, so its results are exact. The
semantic tests store transcript chunks and let the chunk search run without
embeddings: it then matches the chunks by keyword in the database, with the
same filters.

SHARED-DB: users, tokens, recordings, chunks and shares are removed afterwards.
"""

import json
import secrets
from datetime import datetime
from unittest.mock import patch
from urllib.parse import urlencode

import pytest

from src.app import app, db
from src.models import APIToken, InternalShare, Notification, Recording, TranscriptChunk, User
from src.services import search_v1
from src.utils.token_auth import hash_token


@pytest.fixture
def world():
    with app.app_context():
        s = secrets.token_hex(4)
        me = User(username=f"gs_{s}", email=f"gs_{s}@local.test", password="x")
        other = User(username=f"gso_{s}", email=f"gso_{s}@local.test", password="x")
        db.session.add_all([me, other])
        db.session.commit()
        plain = f"tok-{secrets.token_urlsafe(16)}"
        db.session.add(APIToken(user_id=me.id, token_hash=hash_token(plain), name="s"))
        db.session.commit()
        ids = dict(me=me.id, other=other.id, token=plain)

        def recording(title, owner="me", **fields):
            fields.setdefault("status", "COMPLETED")
            r = Recording(user_id=ids[owner], title=title, original_filename="a.wav", **fields)
            db.session.add(r)
            db.session.commit()
            return r.id

        def chunk(recording_id, index, content, speaker=None, start=None, end=None):
            owner = db.session.get(Recording, recording_id).user_id
            db.session.add(TranscriptChunk(recording_id=recording_id, user_id=owner, chunk_index=index,
                                           content=content, speaker_name=speaker, start_time=start, end_time=end))
            db.session.commit()

        ids.update(recording=recording, chunk=chunk)
        yield ids
        db.session.rollback()
        users = [ids["me"], ids["other"]]
        recs = [r.id for r in Recording.query.filter(Recording.user_id.in_(users)).all()]
        if recs:
            for model in (TranscriptChunk, InternalShare):
                model.query.filter(model.recording_id.in_(recs)).delete(synchronize_session=False)
            Recording.query.filter(Recording.id.in_(recs)).delete(synchronize_session=False)
        Notification.query.filter(Notification.user_id.in_(users)).delete(synchronize_session=False)
        APIToken.query.filter(APIToken.user_id.in_(users)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(users)).delete(synchronize_session=False)
        db.session.commit()


def _search(world, **params):
    with app.test_client() as c:
        resp = c.get(f"/api/v1/search?{urlencode(params)}", headers={"Authorization": f"Bearer {world['token']}"})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()


def _ids(body):
    return [h["recording_id"] for h in body["results"]]


# --- keyword hits -------------------------------------------------------------------

def test_a_hit_has_the_share_of_the_words_it_holds_times_the_weight_of_its_field(world):
    segments = [{"speaker": "Dana", "sentence": "The quokka budget freeze.", "start_time": 0.0, "end_time": 3.0}]
    rid = world["recording"]("Quokka budget", meeting_date=datetime(2026, 9, 29, 15), summary="A quokka plan.",
                             transcription=json.dumps(segments))
    common = {"recording_id": rid, "title": "Quokka budget", "meeting_date": "2026-09-29T15:00:00Z"}
    nowhere = {"segment_index": None, "start_time": None, "end_time": None, "speaker": None}
    assert _search(world, q="quokka budget freeze")["results"] == [
        {**common, "field": "transcript", "segment_index": 0, "start_time": 0.0, "end_time": 3.0, "speaker": "Dana",
         "text": "The quokka budget freeze.", "match_spans": [[4, 10], [11, 17], [18, 24]], "score": 0.7},
        {**common, **nowhere, "field": "title", "text": "Quokka budget", "match_spans": [[0, 6], [7, 13]],
         "score": 0.6667},
        {**common, **nowhere, "field": "summary", "text": "A quokka plan.", "match_spans": [[2, 8]], "score": 0.3},
    ]


def test_a_word_given_twice_is_one_word_and_each_place_it_stands_is_marked(world):
    world["recording"]("Wallaby notes and wallaby plans")
    [hit] = _search(world, q="Wallaby wallaby")["results"]
    assert hit["score"] == 1.0
    assert hit["match_spans"] == [[0, 7], [18, 25]]


# --- pages and order ------------------------------------------------------------------

@pytest.mark.parametrize("limit,page,count,has_more", [(3, 1, 3, False), (2, 1, 2, True), (2, 2, 1, False),
                                                       (1, 3, 1, False), (1, 2, 1, True)])
def test_has_more_is_false_on_the_page_that_ends_the_results(world, limit, page, count, has_more):
    for n in ("one", "two", "three"):
        world["recording"](f"Wombat {n}")
    body = _search(world, q="wombat", fields="title", limit=limit, page=page)
    assert (len(body["results"]), body["has_more"]) == (count, has_more)


def test_hits_of_one_score_are_ordered_by_date_then_by_the_newer_recording(world):
    newest = world["recording"]("Numbat a", meeting_date=datetime(2026, 6, 1, 9))
    first_of_day = world["recording"]("Numbat b", meeting_date=datetime(2026, 3, 3, 9))
    second_of_day = world["recording"]("Numbat c", meeting_date=datetime(2026, 3, 3, 9))
    oldest = world["recording"]("Numbat d", meeting_date=datetime(2025, 1, 1, 9),
                                summary="numbat alpha\nnumbat beta")
    assert _ids(_search(world, q="numbat", fields="title")) == [newest, second_of_day, first_of_day, oldest]
    # Two lines of one summary keep the order of the text
    assert [h["text"] for h in _search(world, q="numbat", fields="summary")["results"]] == \
        ["numbat alpha", "numbat beta"]


def test_only_the_newest_recordings_are_read_when_more_match_than_the_cap(world):
    days = [datetime(2026, 5, 5), datetime(2026, 5, 4), datetime(2026, 5, 3), datetime(2026, 5, 3),
            datetime(2026, 1, 1)]
    made = [world["recording"](f"Bilby {n}", meeting_date=day) for n, day in enumerate(days)]
    with patch.object(search_v1, "MAX_CANDIDATES", 3):
        # Of the two of 3 May the one added later is kept
        assert _ids(_search(world, q="bilby", fields="title")) == [made[0], made[1], made[3]]


# --- dates ------------------------------------------------------------------------------

@pytest.mark.parametrize("params,found", [
    ({"date_to": "2025-09-01T10:00:00"}, True),         # a time is an inclusive bound
    ({"date_to": "2025-09-01T09:59:59"}, False),
    ({"date_to": "2025-08-31"}, False),                 # a day ends at its midnight
    ({"date_to": "2025-09-01"}, True),
])
def test_date_to_ends_at_the_given_time_or_at_the_end_of_the_given_day(world, params, found):
    rid = world["recording"]("Dunnart call", meeting_date=datetime(2025, 9, 1, 10))
    assert _ids(_search(world, q="dunnart", **params)) == ([rid] if found else [])


def test_a_recording_without_a_meeting_date_is_filtered_by_the_day_it_was_added(world):
    rid = world["recording"]("Potoroo note", created_at=datetime(2026, 1, 5, 9))
    assert _ids(_search(world, q="potoroo", date_from="2026-01-05", date_to="2026-01-05")) == [rid]
    assert _ids(_search(world, q="potoroo", date_from="2026-01-06")) == []


# --- long texts ---------------------------------------------------------------------------

LONG = {
    # where the word stands: (text, first character shown, last character shown + 1)
    "middle": ("a " * 150 + "echidna" + " b" * 400, 200, 600),
    "start": ("echidna" + " b" * 400, 0, 400),
    "end": ("a " * 400 + "echidna", 407, 807),
}


@pytest.mark.parametrize("where", sorted(LONG))
def test_a_long_text_is_cut_to_400_characters_around_the_first_match(world, where):
    full, start, end = LONG[where]
    world["recording"]("Long", summary=full)
    [hit] = _search(world, q="echidna")["results"]
    before, after = ("…" if start > 0 else ""), ("…" if end < len(full) else "")
    assert hit["text"] == before + full[start:end] + after
    assert len(hit["text"]) == 400 + len(before) + len(after)
    [[a, b]] = hit["match_spans"]
    assert hit["text"][a:b] == "echidna" and a == full.index("echidna") - start + len(before)


# --- semantic search -----------------------------------------------------------------------

@pytest.fixture
def semantic():
    """Semantic mode switched on, with a chunk search that runs without embeddings."""
    with patch.object(search_v1, "semantic_available", return_value=True), \
            patch("src.services.embeddings.EMBEDDINGS_AVAILABLE", False), \
            patch("src.app.ENABLE_INTERNAL_SHARING", True):
        yield


def test_a_semantic_hit_names_its_recording_time_and_speaker(world, semantic):
    rid = world["recording"]("Glider sync", meeting_date=datetime(2026, 9, 29, 15))
    world["chunk"](rid, 0, "The glider budget is frozen.", speaker="Dana", start=754.2, end=761.0)
    body = _search(world, q="glider", mode="semantic")
    assert body["page"] == 1 and body["has_more"] is False
    [hit] = body["results"]
    score = hit.pop("score")
    assert hit == {"recording_id": rid, "title": "Glider sync", "meeting_date": "2026-09-29T15:00:00Z",
                   "field": "transcript", "segment_index": None, "start_time": 754.2, "end_time": 761.0,
                   "speaker": "Dana", "text": "The glider budget is frozen.", "match_spans": []}
    assert 0 < score <= 1


def test_semantic_search_reads_the_recordings_asked_for_and_the_scope(world, semantic):
    first = world["recording"]("Quoll one", meeting_date=datetime(2026, 9, 1, 9))
    second = world["recording"]("Quoll two", meeting_date=datetime(2026, 9, 2, 9))
    shared = world["recording"]("Quoll shared", owner="other", meeting_date=datetime(2026, 9, 3, 9),
                                transcription="The quoll plan.")
    for rid in (first, second, shared):
        world["chunk"](rid, 0, "The quoll plan.")
    db.session.add(InternalShare(recording_id=shared, owner_id=world["other"], shared_with_user_id=world["me"]))
    db.session.commit()
    assert sorted(_ids(_search(world, q="quoll", mode="semantic"))) == [first, second]
    assert _ids(_search(world, q="quoll", mode="semantic", recording_ids=str(second))) == [second]
    assert sorted(_ids(_search(world, q="quoll", mode="semantic", scope="all"))) == [first, second, shared]
    assert _ids(_search(world, q="quoll", mode="semantic", scope="shared")) == [shared]


@pytest.mark.parametrize("params,found", [
    (dict(date_from="2026-09-02"), ["second", "third", "undated"]),
    (dict(date_to="2026-09-02"), ["first", "second"]),
    (dict(date_from="2026-09-02", date_to="2026-09-02"), ["second"]),
    (dict(date_from="2026-09-02T10:00:00Z"), ["third", "undated"]),
    (dict(date_from="2026-09-04", date_field="created_at"), ["first", "second", "third", "undated"]),
])
def test_semantic_search_filters_by_date_as_keyword_search_does(world, semantic, params, found):
    ids = {"first": world["recording"]("Numbat one", meeting_date=datetime(2026, 9, 1, 9)),
           "second": world["recording"]("Numbat two", meeting_date=datetime(2026, 9, 2, 9)),
           "third": world["recording"]("Numbat three", meeting_date=datetime(2026, 9, 3, 9)),
           # Without a meeting date, the day the recording was added is read
           "undated": world["recording"]("Numbat four", created_at=datetime(2026, 9, 5, 9))}
    for name in ("first", "second", "third"):
        db.session.get(Recording, ids[name]).created_at = datetime(2026, 9, 6, 9)
    db.session.commit()
    for rid in ids.values():
        world["chunk"](rid, 0, "The numbat plan.")
    body = _search(world, q="numbat", mode="semantic", **params)
    assert sorted(_ids(body)) == sorted(ids[name] for name in found)
    assert sorted(_ids(_search(world, q="numbat", **params))) == sorted(_ids(body))


def test_a_speaker_filter_reads_further_than_the_limit(world, semantic):
    rid = world["recording"]("Bettong sync", meeting_date=datetime(2026, 9, 29, 15))
    # Dana's chunks hold both words and rank first; Omar's hold one
    for n in range(3):
        world["chunk"](rid, n, f"The bettong budget, part {n}.", speaker="Dana")
    for n in range(3, 6):
        world["chunk"](rid, n, f"A bettong remark {n}.", speaker="Omar")
    hits = _search(world, q="bettong budget", mode="semantic", speaker="omar", limit=2)["results"]
    assert [h["speaker"] for h in hits] == ["Omar", "Omar"]
    # Without a speaker the limit is the number of chunks read, above the default of the chunk search
    for n in range(6, 9):
        world["chunk"](rid, n, f"The bettong budget, part {n}.", speaker="Dana")
    assert len(_search(world, q="bettong budget", mode="semantic", limit=7)["results"]) == 7


@pytest.mark.parametrize("inquire,embeddings,available", [
    ("true", True, True), ("TRUE", True, True), ("true", False, False), ("false", True, False),
    (None, True, False),
])
def test_semantic_search_needs_inquire_mode_and_embeddings(monkeypatch, inquire, embeddings, available):
    if inquire is None:
        monkeypatch.delenv("ENABLE_INQUIRE_MODE", raising=False)
    else:
        monkeypatch.setenv("ENABLE_INQUIRE_MODE", inquire)
    monkeypatch.setattr("src.services.embeddings.EMBEDDINGS_AVAILABLE", embeddings)
    assert search_v1.semantic_available() is available
