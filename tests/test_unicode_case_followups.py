"""Searches and lookups outside the first fix of #837 match letters outside
ASCII in any case on SQLite, as they do on PostgreSQL.

SQLite's LIKE and lower() fold A-Z only. The API v1 list search, the admin
user search, the user search of the share dialog, the lookup of an account
by email and the participant and keyword matching of Inquire compared with
ILIKE or lower(): "встреча" did not find "Встреча". They use text_contains
and text_equals of src/utils/search.py now.

Each test fails on SQLite before the change and passes on both databases
after it. PostgreSQL folded these letters before and is unchanged.

SHARED-DB: every assertion is scoped to the user and recordings the test
made, and the rows of each test are removed after it.
"""

import os
import sys
import uuid
from functools import partial

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import APIToken, Recording, TranscriptChunk, User

from tests.support import login_client

app.config["WTF_CSRF_ENABLED"] = False

_client = partial(login_client, app)

_made = []


def _user(username=None, email=None, is_admin=False):
    suffix = uuid.uuid4().hex[:8]
    user = User(username=username or f"ucf_{suffix}", email=email or f"ucf_{suffix}@local.test",
                password="x", is_admin=is_admin)
    db.session.add(user)
    db.session.commit()
    _made.append(user.id)
    return user


@pytest.fixture(autouse=True)
def _remove_rows():
    """Other modules list every account: no user of this module is left behind."""
    yield
    users, _made[:] = list(_made), []
    if not users:
        return
    with app.app_context():
        db.session.rollback()
        for model in (TranscriptChunk, APIToken, Recording):
            model.query.filter(model.user_id.in_(users)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(users)).delete(synchronize_session=False)
        db.session.commit()


def _recording(user, title="r", participants=None, **fields):
    rec = Recording(user_id=user.id, title=title, participants=participants, status="COMPLETED",
                    audio_path="local://recordings/x.mp3", original_filename="x.mp3", **fields)
    db.session.add(rec)
    db.session.commit()
    return rec


def _chunk(rec, index, content, speaker=None):
    chunk = TranscriptChunk(recording_id=rec.id, user_id=rec.user_id, chunk_index=index,
                            content=content, speaker_name=speaker)
    db.session.add(chunk)
    db.session.commit()
    return chunk


# --- API v1: GET /api/v1/recordings?q= --------------------------------------

def test_the_v1_list_search_finds_titles_and_participants_outside_ascii(ctx):
    from src.utils.token_auth import hash_token
    user = _user()
    by_title = _recording(user, title="Встреча с заказчиком")
    by_person = _recording(user, title="Weekly", participants="Élodie Åberg, Ana")
    other = _recording(user, title="Budget review", participants="John")
    plain = f"tok-{uuid.uuid4().hex}"
    db.session.add(APIToken(user_id=user.id, token_hash=hash_token(plain), name="ucf"))
    db.session.commit()
    client = app.test_client()

    def ids(q):
        resp = client.get("/api/v1/recordings", query_string={"q": q, "per_page": 100},
                          headers={"Authorization": f"Bearer {plain}"})
        assert resp.status_code == 200, resp.get_json()
        return {r["id"] for r in resp.get_json()["recordings"]}

    for typed in ("Встреча", "встреча", "ВСТРЕЧА", "с ЗАКАЗЧИКОМ"):
        assert ids(typed) == {by_title.id}, typed
    for typed in ("Élodie", "élodie", "ÉLODIE", "åberg", "ÅBERG"):
        assert ids(typed) == {by_person.id}, typed
    # ASCII as before, and the wildcards of LIKE stay text.
    assert ids("budget") == {other.id} and ids("BUDGET") == {other.id}
    assert ids("встреч%") == set() and ids("встреч_") == set() and ids("олег") == set()


# --- the admin user list: GET /admin/users?search= --------------------------

def test_the_admin_user_search_finds_usernames_and_emails_outside_ascii(ctx):
    suffix = uuid.uuid4().hex[:6]
    admin = _user(is_admin=True)
    ivan = _user(username=f"Иван{suffix}", email=f"iv_{suffix}@local.test")
    osten = _user(username=f"os_{suffix}", email=f"Östen.Åberg_{suffix}@local.test")
    client = _client(admin)

    def ids(search):
        resp = client.get("/admin/users", query_string={"search": search, "per_page": 100})
        assert resp.status_code == 200, resp.get_json()
        return {u["id"] for u in resp.get_json()["users"]}

    for typed in (f"Иван{suffix}", f"иван{suffix}", f"ИВАН{suffix.upper()}"):
        assert ids(typed) == {ivan.id}, typed
    for typed in (f"Östen.Åberg_{suffix}", f"östen.åberg_{suffix}", f"ÖSTEN.ÅBERG_{suffix.upper()}"):
        assert ids(typed) == {osten.id}, typed
    assert ids(f"iv_{suffix}".upper()) == {ivan.id}
    assert ids(f"иван{suffix}%") == set() and ids(f"пётр{suffix}") == set()


# --- the share dialog: src/services/user_lookup.py ---------------------------

def test_an_account_is_found_by_its_email_in_any_case_outside_ascii(ctx):
    from src.services import user_lookup
    suffix = uuid.uuid4().hex[:6]
    stored = f"Östen.Åberg_{suffix}@Local.Test"      # as an SSO provider may send it
    user = _user(email=stored)
    for typed in (stored, stored.lower(), stored.upper(), f"  {stored.lower()} "):
        found = user_lookup.find_user_exactly(typed)
        assert found is not None and found.id == user.id, typed
    assert user_lookup.find_user_exactly(f"osten.aberg_{suffix}@local.test") is None
    assert user_lookup.find_user_exactly(f"%_{suffix}@local.test") is None


def test_the_user_search_finds_part_of_a_username_outside_ascii(ctx):
    from src.services import user_lookup
    suffix = uuid.uuid4().hex[:6]
    requester = _user()
    ivan = _user(username=f"Иван{suffix}")
    _user(username=f"Пётр{suffix}")

    def found(query):
        return [u.id for u in user_lookup.search_users(requester, query, scope=user_lookup.SCOPE_EVERYONE)]

    for typed in (f"иван{suffix}", f"ИВАН{suffix.upper()}", f"ван{suffix}"):
        assert found(typed) == [ivan.id], typed
    # The exact level still wants the username as it is written.
    exact = user_lookup.search_users(requester, f"иван{suffix}", scope=user_lookup.SCOPE_EXACT)
    assert exact == []
    assert found(f"иван{suffix}_") == []


# --- sign-in and SSO: User.find_by_email --------------------------------------

def test_find_by_email_matches_a_stored_capital_outside_ascii(ctx):
    suffix = uuid.uuid4().hex[:6]
    stored = f"Élodie.Ωμέγα_{suffix}@Local.Test"
    user = _user(email=stored)
    for typed in (stored, stored.lower(), stored.upper(), f" {stored.lower()} "):
        found = User.find_by_email(typed)
        assert found is not None and found.id == user.id, typed
    assert User.find_by_email(f"elodie.ωμέγα_{suffix}@local.test") is None
    assert User.find_by_email("") is None and User.find_by_email(None) is None


# --- Inquire: keyword search and participant filters --------------------------

def test_the_keyword_search_finds_words_outside_ascii_in_any_case(ctx):
    from src.services.embeddings import basic_text_search_chunks
    user = _user()
    rec = _recording(user, title="r", participants="Иван Петров")
    hit = _chunk(rec, 0, "Иван: Бюджет на Следующий квартал утверждён.")
    _chunk(rec, 1, "Ana: The roadmap is unchanged.")

    def found(query, **kwargs):
        return [chunk.id for chunk, _score in basic_text_search_chunks(user.id, query, top_k=5, **kwargs)]

    for typed in ("бюджет", "БЮДЖЕТ", "Бюджет", "следующий квартал", "СЛЕДУЮЩИЙ КВАРТАЛ"):
        assert found(typed) == [hit.id], typed
    assert found("roadmap") != [] and hit.id not in found("roadmap")
    assert found("бюджет%") == [] and found("зарплата") == []
    # The speaker filter of the Inquire page reads the participants.
    for name in ("Иван", "иван", "ИВАН ПЕТРОВ"):
        assert found("бюджет", filters={"speaker_names": [name]}) == [hit.id], name
    assert found("бюджет", filters={"speaker_names": ["олег"]}) == []


def test_the_phrase_of_a_keyword_search_ranks_first_outside_ascii(ctx):
    """The score counts the words and the whole phrase in SQL, before the
    limit: the chunk with the phrase comes before one with a single word."""
    from src.services.embeddings import basic_text_search_chunks
    user = _user()
    rec = _recording(user)
    single = _chunk(rec, 0, "Квартал закрыт.")
    phrase = _chunk(rec, 1, "Следующий Квартал начнётся в июле.")
    found = [chunk.id for chunk, _score in basic_text_search_chunks(user.id, "следующий квартал", top_k=5)]
    assert found == [phrase.id, single.id]


def test_the_scope_of_inquire_filters_by_a_speaker_outside_ascii(ctx):
    from src.services.inquire_agent import resolve_allowed_recording_ids
    user = _user()
    with_ivan = _recording(user, participants="Иван Петров, Ana")
    _recording(user, participants="John")
    for name in ("Иван", "иван", "ПЕТРОВ"):
        assert resolve_allowed_recording_ids(user.id, {"speaker_names": [name]}) == {with_ivan.id}, name
    assert resolve_allowed_recording_ids(user.id, {"speaker_names": ["ana"]}) == {with_ivan.id}
    assert resolve_allowed_recording_ids(user.id, {"speaker_names": ["олег"]}) == set()


def test_the_inquire_tools_match_participants_and_text_outside_ascii(ctx):
    from src.services import inquire_agent as ia
    user = _user()
    rec = _recording(user, title="Встреча Совета", participants="Иван Петров",
                     summary="Решение: Бюджет утверждён.")
    other = _recording(user, title="Weekly", participants="John", summary="Nothing new.")
    _chunk(rec, 0, "Иван Петров: Бюджет утверждён единогласно.", speaker="Иван Петров")
    tools = ia.ToolContext(user.id, {}, {rec.id, other.id}, {"summaries": True, "notes": False})

    for name in ("Иван", "иван", "ИВАН"):
        listed = ia.tool_list_recordings(tools, {"participant": name})
        assert [r["recording_id"] for r in listed["recordings"]] == [rec.id], name
    assert ia.tool_list_recordings(tools, {"participant": "ив%н"})["total_in_scope"] == 0
    # The speaker filter of the Inquire page narrows the tools the same way.
    for name, expected in (("ИВАН", [rec.id]), ("олег", [])):
        filtered = ia.ToolContext(user.id, {"speaker_names": [name]}, {rec.id, other.id},
                                  {"summaries": True, "notes": False})
        assert [r["recording_id"] for r in ia.tool_list_recordings(filtered, {})["recordings"]] == expected, name
        found = ia.tool_search_text(filtered, {"query": "бюджет"})
        assert {hit["recording_id"] for hit in found["results"]} == set(expected), name

    for query in ("бюджет", "БЮДЖЕТ", "Бюджет утверждён"):
        result = ia.tool_search_text(tools, {"query": query})
        fields = sorted({hit["field"] for hit in result["results"]})
        assert fields == ["summary", "transcript"], query
        assert {hit["recording_id"] for hit in result["results"]} == {rec.id}, query
    titles = ia.tool_search_text(tools, {"query": "ВСТРЕЧА совета", "match": "all_words", "fields": ["title"]})
    assert [hit["recording_id"] for hit in titles["results"]] == [rec.id]
    by_speaker = ia.tool_search_text(tools, {"query": "бюджет", "speakers": ["иван петров"]})
    assert {hit["recording_id"] for hit in by_speaker["results"]} == {rec.id}
    assert ia.tool_search_text(tools, {"query": "бюджет", "speakers": ["олег"]})["result_count"] == 0
    assert ia.tool_search_text(tools, {"query": "зарплата"})["result_count"] == 0
