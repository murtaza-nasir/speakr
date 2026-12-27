#!/usr/bin/env python3
"""
Coverage-focused tests for src/services/embeddings.py.

These complement the existing targeted tests:
  - tests/test_embedding_api_mode.py        (mode selection / generate_embeddings API path)
  - tests/test_embedding_identifier_compat.py (identifier migration at startup)

Here we fill the gaps: chunk_transcription splitting, process_recording_chunks
(happy path, idempotency, empty/short transcript, embedding failure rollback,
length mismatch rollback), serialize/deserialize gating, the API retry/backoff
machinery (_api_embed, _is_transient_embedding_error, token tracking), provider
client init, get_accessible_recording_ids, and basic_text_search_chunks +
semantic_search_chunks (including the API-mode and fallback paths).

All heavy/external pieces are mocked at the embeddings.py import site, so the
suite is fully offline and hermetic. The local sentence-transformers model is
NOT installed in the test image, so local-mode tests stub the model object.

Run (pytest only — these rely on conftest.py's isolated DB):
  pytest tests/test_cov_embeddings.py -q
"""

import importlib
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from sqlalchemy import event

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.app import app, db  # noqa: E402
from src.models import InternalShare, Recording, TranscriptChunk, User  # noqa: E402

import src.services.embeddings as emb_default  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_ENV_KEYS = (
    "EMBEDDING_MODEL", "EMBEDDING_BASE_URL", "EMBEDDING_API_KEY",
    "EMBEDDING_DIMENSIONS", "EMBEDDING_API_MAX_RETRIES",
    "EMBEDDING_API_BACKOFF_SECONDS", "ENABLE_INTERNAL_SHARING",
)


def _reload_embeddings(**env):
    """Reload the embeddings module with a clean set of env overrides.

    Returns the freshly reloaded module object. Any global on that object
    (USE_API_EMBEDDINGS, EMBEDDINGS_AVAILABLE, etc.) reflects the env passed.
    """
    saved = {k: os.environ.get(k) for k in _ENV_KEYS}
    for k in _ENV_KEYS:
        os.environ.pop(k, None)
    for k, v in env.items():
        if v is not None:
            os.environ[k] = str(v)
    import src.services.embeddings as emb
    importlib.reload(emb)
    return emb, saved


def _restore_env(saved):
    for k, v in saved.items():
        os.environ.pop(k, None)
        if v is not None:
            os.environ[k] = v
    importlib.reload(emb_default)


@pytest.fixture
def local_emb():
    """Reload embeddings in default (local) mode without sentence-transformers.

    CI installs requirements.txt only, where the library is absent; the full
    image and a developer venv have it. Hiding it during the reload gives
    every environment the CI behaviour these tests describe."""
    with patch.dict(sys.modules, {"sentence_transformers": None}):
        emb, saved = _reload_embeddings()
    yield emb
    _restore_env(saved)


@pytest.fixture
def api_emb():
    """Reload embeddings in API mode (EMBEDDING_BASE_URL set)."""
    emb, saved = _reload_embeddings(
        EMBEDDING_BASE_URL="http://localhost:9999/v1",
        EMBEDDING_API_KEY="not-needed",
        EMBEDDING_MODEL="bge-test",
        EMBEDDING_API_MAX_RETRIES="3",
        EMBEDDING_API_BACKOFF_SECONDS="0",  # no real sleeping in tests
    )
    yield emb
    _restore_env(saved)


_USER_SEQ = [0]


def _make_user():
    """Create a unique user scoped to this test file (shared session DB)."""
    _USER_SEQ[0] += 1
    suffix = f"cov_emb_{os.getpid()}_{_USER_SEQ[0]}"
    u = User(username=suffix[:20], email=f"{suffix}@example.test", password="x")
    db.session.add(u)
    db.session.commit()
    return u


def _make_recording(user, transcription, **kw):
    r = Recording(
        user_id=user.id,
        transcription=transcription,
        title=kw.pop("title", "cov-emb-rec"),
        status="COMPLETED",
        **kw,
    )
    db.session.add(r)
    db.session.commit()
    return r


def _fixed_vectors(texts, dim=4):
    """Deterministic fixed-dim vectors, one per text."""
    out = []
    for i, _ in enumerate(texts):
        out.append(np.full(dim, float(i + 1), dtype=np.float32))
    return out


# ===========================================================================
# chunk_transcription
# ===========================================================================

def test_chunk_empty_returns_empty(local_emb):
    assert local_emb.chunk_transcription("") == []
    assert local_emb.chunk_transcription(None) == []


@pytest.mark.parametrize("text,max_chunk_length", [
    pytest.param("A short transcript.", 500, id="below_the_limit"),
    pytest.param("x" * 50, 50, id="exactly_at_the_limit"),
])
def test_chunk_short_returns_single(local_emb, text, max_chunk_length):
    assert local_emb.chunk_transcription(text, max_chunk_length=max_chunk_length) == [text]


def test_chunk_long_text_splits_multiple(local_emb):
    text = ("Sentence one is here. " * 60).strip()
    chunks = local_emb.chunk_transcription(text, max_chunk_length=100, overlap=10)
    assert len(chunks) > 1
    # every chunk fits roughly within the bound (sentence breaks can shorten)
    assert all(len(c) <= 100 for c in chunks)
    # reconstructable-ish: each chunk is non-empty stripped text
    assert all(c == c.strip() and c for c in chunks)


def test_chunk_respects_sentence_boundary(local_emb):
    # Build text where a sentence ends near the boundary so the splitter
    # breaks at the period rather than mid-word.
    first = "This is the opening sentence and it keeps going for a while. "
    second = "Then the next sentence begins after the boundary point here."
    text = first + second
    chunks = local_emb.chunk_transcription(text, max_chunk_length=len(first) + 5, overlap=5)
    assert len(chunks) >= 2
    assert chunks[0].endswith(".")


def test_chunk_sentence_boundary_requires_following_space(local_emb):
    # MUTATION TARGET (line 248): the boundary check is
    #   `i + 1 < len(transcription) and transcription[i + 1].isspace()`
    # i.e. a '.'/'!'/'?' only counts as a sentence break when the NEXT
    # character is whitespace. This rejects the dot inside "3.14".
    #
    # With max_chunk_length=40 the window scans indices 0..39, which contains
    # two periods: index 11 ("home.", followed by a space) and index 18 (the
    # dot in "3.14", followed by '1'). The `and` keeps only the period+space
    # break at 12, so chunk 0 == "I went home.". If `and` is mutated to `or`,
    # the bare '3.' dot at 18 also qualifies, pushing the split to index 19 and
    # making chunk 0 == "I went home. The 3." instead.
    text = "I went home. The 3.14 value is large and stuff here too."
    assert len(text) > 40  # ensure it actually splits
    chunks = local_emb.chunk_transcription(text, max_chunk_length=40, overlap=10)
    assert chunks[0] == "I went home."


def test_chunk_no_overlap_infinite_loop_guard(local_emb):
    # A single huge token with no sentence boundaries still terminates.
    text = "a" * 2000
    chunks = local_emb.chunk_transcription(text, max_chunk_length=100, overlap=50)
    assert len(chunks) > 1
    assert all(chunks)


# ===========================================================================
# serialize_embedding / deserialize_embedding
# ===========================================================================

def test_serialize_roundtrip_when_available(api_emb):
    # api_emb mode => EMBEDDINGS_AVAILABLE is True.
    assert api_emb.EMBEDDINGS_AVAILABLE is True
    vec = np.array([1.0, 2.0, 3.0], dtype=np.float32)
    blob = api_emb.serialize_embedding(vec)
    assert isinstance(blob, (bytes, bytearray))
    back = api_emb.deserialize_embedding(blob)
    assert np.allclose(back, vec)
    assert back.dtype == np.float32


def test_serialize_none_returns_none(api_emb):
    assert api_emb.serialize_embedding(None) is None
    assert api_emb.deserialize_embedding(None) is None


def test_serialize_gated_off_when_unavailable(local_emb):
    # Default/local mode in the test image: ST not installed, no API URL =>
    # EMBEDDINGS_AVAILABLE is False, so serialize/deserialize return None.
    assert local_emb.EMBEDDINGS_AVAILABLE is False
    vec = np.array([1.0, 2.0], dtype=np.float32)
    assert local_emb.serialize_embedding(vec) is None
    blob = vec.tobytes()
    assert local_emb.deserialize_embedding(blob) is None


# ===========================================================================
# _is_transient_embedding_error
# ===========================================================================

_TRANSIENT_MESSAGES = [
    "Connection timed out",
    "rate limit exceeded",
    "429 Too Many Requests",
    "503 Service Unavailable",
    "The server is overloaded, please try again",
    "connection reset by peer",
]
_NON_TRANSIENT_MESSAGES = [
    "invalid api key",
    "model not found",
    "401 Unauthorized",
    "no such model",
]


@pytest.mark.parametrize("msg,transient", [
    *[pytest.param(m, True, id=f"transient: {m}") for m in _TRANSIENT_MESSAGES],
    *[pytest.param(m, False, id=f"not transient: {m}") for m in _NON_TRANSIENT_MESSAGES],
])
def test_transient_errors_detected(api_emb, msg, transient):
    assert api_emb._is_transient_embedding_error(Exception(msg)) is transient


# ===========================================================================
# get_embedding_api_client / get_embedding_model
# ===========================================================================

def test_get_api_client_none_in_local_mode(local_emb):
    with app.app_context():
        assert local_emb.get_embedding_api_client() is None


def test_get_embedding_model_none_without_local_lib(local_emb):
    # Without sentence-transformers the model is not loaded at all.
    loader = MagicMock()
    with app.app_context():
        with patch.object(local_emb, "SentenceTransformer", loader):
            local_emb._embedding_model = None
            assert local_emb.get_embedding_model() is None
    loader.assert_not_called()


def test_get_embedding_model_none_in_api_mode_even_with_local_lib(api_emb):
    # MUTATION TARGET (line 77): `if USE_API_EMBEDDINGS or not
    # LOCAL_EMBEDDINGS_AVAILABLE: return None`. In API mode the local
    # sentence-transformers model must NEVER be loaded, even if the local lib
    # is present. Force LOCAL_EMBEDDINGS_AVAILABLE True and stub
    # SentenceTransformer so that, were the guard mutated `or`->`and`
    # (USE_API_EMBEDDINGS True, not LOCAL == False => the whole guard goes
    # False), the function would fall through and construct/return a model.
    # The original short-circuits on USE_API_EMBEDDINGS and returns None.
    fake_model = MagicMock()
    with app.app_context():
        with patch.object(api_emb, "LOCAL_EMBEDDINGS_AVAILABLE", True):
            with patch.object(api_emb, "SentenceTransformer",
                              MagicMock(return_value=fake_model)):
                api_emb._embedding_model = None
                assert api_emb.get_embedding_model() is None


def test_get_api_client_initialises_and_caches(api_emb):
    fake_client = MagicMock()
    fake_openai = MagicMock(return_value=fake_client)
    fake_llm = MagicMock(llm_timeout=30, LLM_MAX_RETRIES=2, http_client_no_proxy=None)
    with app.app_context():
        with patch.dict("sys.modules", {"openai": MagicMock(OpenAI=fake_openai),
                                          "src.services.llm": fake_llm}):
            c1 = api_emb.get_embedding_api_client()
            c2 = api_emb.get_embedding_api_client()
    assert c1 is fake_client
    assert c2 is fake_client  # cached, only constructed once
    fake_openai.assert_called_once()


def test_get_api_client_handles_init_failure(api_emb):
    boom = MagicMock(side_effect=RuntimeError("boom"))
    with app.app_context():
        with patch.dict("sys.modules", {"openai": MagicMock(OpenAI=boom),
                                          "src.services.llm": MagicMock()}):
            assert api_emb.get_embedding_api_client() is None


# ===========================================================================
# _api_embed
# ===========================================================================

def _client_returning(vectors):
    resp = MagicMock()
    resp.data = [MagicMock(embedding=list(v)) for v in vectors]
    resp.usage = None
    client = MagicMock()
    client.embeddings.create.return_value = resp
    return client


def test_api_embed_empty_texts_does_not_call_client(api_emb):
    # MUTATION TARGET (line 158): `if client is None or not texts:` must
    # short-circuit on empty `texts` EVEN WHEN a client exists. The earlier
    # `== []` assertion alone is insufficient: with the `or`->`and` mutation
    # the function would proceed to call the client (whose MagicMock response
    # then raises inside the comprehension and is swallowed back to []), so the
    # result stays [] but the client IS now hit. Asserting the client was never
    # called is what actually kills the mutation.
    client = MagicMock()
    with app.app_context():
        with patch.object(api_emb, "get_embedding_api_client", return_value=client):
            assert api_emb._api_embed([]) == []
    client.embeddings.create.assert_not_called()


def test_api_embed_no_client_returns_empty(api_emb):
    with app.app_context():
        with patch.object(api_emb, "get_embedding_api_client", return_value=None):
            assert api_emb._api_embed(["x"]) == []


def test_api_embed_success(api_emb):
    client = _client_returning([[0.1, 0.2], [0.3, 0.4]])
    with app.app_context():
        with patch.object(api_emb, "get_embedding_api_client", return_value=client):
            out = api_emb._api_embed(["a", "b"])
    assert len(out) == 2
    assert all(v.dtype == np.float32 for v in out)
    assert np.allclose(out[0], [0.1, 0.2])


def test_api_embed_sends_float_encoding_format(api_emb):
    # OpenAI SDK v2 defaults to base64, which some OpenAI-compatible
    # providers cannot produce; float must be requested explicitly (PR #352).
    client = _client_returning([[0.1, 0.2]])
    with app.app_context():
        with patch.object(api_emb, "get_embedding_api_client", return_value=client):
            api_emb._api_embed(["x"])
    assert client.embeddings.create.call_args.kwargs["encoding_format"] == "float"


def test_api_embed_drops_dimensions_on_provider_rejection(api_emb):
    # Models without Matryoshka support (e.g. BAAI/bge-m3) 400 on the
    # 'dimensions' parameter. The call must retry without it and remember
    # the rejection for later calls instead of failing the pipeline (PR #352).
    emb, saved = _reload_embeddings(
        EMBEDDING_BASE_URL="http://localhost:9999/v1",
        EMBEDDING_MODEL="bge-m3",
        EMBEDDING_DIMENSIONS="8",
        EMBEDDING_API_BACKOFF_SECONDS="0",
    )
    try:
        resp = MagicMock()
        resp.data = [MagicMock(embedding=[0.0] * 8)]
        resp.usage = None
        client = MagicMock()
        client.embeddings.create.side_effect = [
            Exception("400: extra_forbidden - dimensions is not supported"),
            resp,
        ]
        with app.app_context():
            with patch.object(emb, "get_embedding_api_client", return_value=client):
                out = emb._api_embed(["x"])
        assert len(out) == 1
        first, second = client.embeddings.create.call_args_list
        assert "dimensions" in first.kwargs
        assert "dimensions" not in second.kwargs

        # A later call must skip dimensions from the start.
        client2 = _client_returning([[0.0] * 8])
        with app.app_context():
            with patch.object(emb, "get_embedding_api_client", return_value=client2):
                emb._api_embed(["y"])
        assert "dimensions" not in client2.embeddings.create.call_args.kwargs
    finally:
        _restore_env(saved)


def test_api_embed_dimensions_kept_when_supported(api_emb):
    # A provider that accepts dimensions keeps receiving it on every call.
    emb, saved = _reload_embeddings(
        EMBEDDING_BASE_URL="http://localhost:9999/v1",
        EMBEDDING_MODEL="text-embedding-3-large",
        EMBEDDING_DIMENSIONS="8",
        EMBEDDING_API_BACKOFF_SECONDS="0",
    )
    try:
        client = _client_returning([[0.0] * 8])
        with app.app_context():
            with patch.object(emb, "get_embedding_api_client", return_value=client):
                emb._api_embed(["x"])
                emb._api_embed(["y"])
        assert client.embeddings.create.call_count == 2
        for call in client.embeddings.create.call_args_list:
            assert call.kwargs["dimensions"] == 8
    finally:
        _restore_env(saved)


def test_api_embed_retries_then_succeeds(api_emb):
    resp = MagicMock()
    resp.data = [MagicMock(embedding=[1.0, 2.0])]
    resp.usage = None
    client = MagicMock()
    # First two calls transient-fail, third succeeds.
    client.embeddings.create.side_effect = [
        Exception("connection timeout"),
        Exception("503 service unavailable"),
        resp,
    ]
    with app.app_context():
        with patch.object(api_emb, "get_embedding_api_client", return_value=client):
            with patch.object(api_emb.time, "sleep"):
                out = api_emb._api_embed(["x"])
    assert len(out) == 1
    assert client.embeddings.create.call_count == 3


def test_api_embed_non_transient_fails_fast(api_emb):
    client = MagicMock()
    client.embeddings.create.side_effect = Exception("invalid api key")
    with app.app_context():
        with patch.object(api_emb, "get_embedding_api_client", return_value=client):
            out = api_emb._api_embed(["x"])
    # Permanent error -> single attempt, empty result.
    assert out == []
    assert client.embeddings.create.call_count == 1


def test_api_embed_exhausts_retries_returns_empty(api_emb):
    client = MagicMock()
    client.embeddings.create.side_effect = Exception("rate limit hit")
    with app.app_context():
        with patch.object(api_emb, "get_embedding_api_client", return_value=client):
            with patch.object(api_emb.time, "sleep"):
                out = api_emb._api_embed(["x"])
    assert out == []
    assert client.embeddings.create.call_count == 3  # max attempts


@pytest.mark.parametrize("extra", [{"cost": 0.0001}, {"total_cost_microdollars": 100}],
                         ids=["openrouter", "trustedrouter"])
def test_api_embed_records_token_usage(api_emb, extra):
    resp = MagicMock()
    resp.data = [MagicMock(embedding=[1.0, 2.0])]
    usage = MagicMock()
    usage.model_extra = extra
    usage.prompt_tokens = 11
    usage.total_tokens = 11
    resp.usage = usage
    client = MagicMock()
    client.embeddings.create.return_value = resp

    tracker = MagicMock()
    fake_tt_mod = MagicMock(token_tracker=tracker)
    with app.app_context():
        with patch.object(api_emb, "get_embedding_api_client", return_value=client):
            with patch.dict("sys.modules", {"src.services.token_tracking": fake_tt_mod}):
                out = api_emb._api_embed(["x"], user_id=123)
    assert len(out) == 1
    tracker.record_usage.assert_called_once()
    kwargs = tracker.record_usage.call_args.kwargs
    assert kwargs["user_id"] == 123
    assert kwargs["operation_type"] == "embedding"
    assert kwargs["total_tokens"] == 11
    assert kwargs["cost"] == pytest.approx(0.0001)


def test_api_embed_usage_tracking_failure_is_swallowed(api_emb):
    resp = MagicMock()
    resp.data = [MagicMock(embedding=[1.0, 2.0])]
    usage = MagicMock()
    usage.model_extra = {}
    usage.prompt_tokens = 5
    usage.total_tokens = 5
    resp.usage = usage
    client = MagicMock()
    client.embeddings.create.return_value = resp

    tracker = MagicMock()
    tracker.record_usage.side_effect = RuntimeError("db down")
    fake_tt_mod = MagicMock(token_tracker=tracker)
    with app.app_context():
        with patch.object(api_emb, "get_embedding_api_client", return_value=client):
            with patch.dict("sys.modules", {"src.services.token_tracking": fake_tt_mod}):
                out = api_emb._api_embed(["x"], user_id=1)
    # Tracking blew up but embedding result is still returned.
    assert len(out) == 1


# ===========================================================================
# generate_embeddings (local-mode branches; API branch covered elsewhere)
# ===========================================================================

def test_generate_embeddings_empty_input(local_emb):
    assert local_emb.generate_embeddings([]) == []


def test_generate_embeddings_local_unavailable(local_emb):
    # No local lib, no API => warning + empty.
    with app.app_context():
        assert local_emb.generate_embeddings(["x"]) == []


def test_generate_embeddings_local_model_path(local_emb):
    # Simulate a loaded local model by patching get_embedding_model and
    # flipping LOCAL_EMBEDDINGS_AVAILABLE on.
    fake_model = MagicMock()
    fake_model.encode.return_value = [np.array([0.1, 0.2], dtype=np.float64),
                                       np.array([0.3, 0.4], dtype=np.float64)]
    with app.app_context():
        with patch.object(local_emb, "LOCAL_EMBEDDINGS_AVAILABLE", True):
            with patch.object(local_emb, "get_embedding_model", return_value=fake_model):
                out = local_emb.generate_embeddings(["a", "b"])
    assert len(out) == 2
    assert all(v.dtype == np.float32 for v in out)


def test_generate_embeddings_local_model_none(local_emb):
    with app.app_context():
        with patch.object(local_emb, "LOCAL_EMBEDDINGS_AVAILABLE", True):
            with patch.object(local_emb, "get_embedding_model", return_value=None):
                assert local_emb.generate_embeddings(["a"]) == []


def test_generate_embeddings_local_encode_raises(local_emb):
    fake_model = MagicMock()
    fake_model.encode.side_effect = RuntimeError("cuda oom")
    with app.app_context():
        with patch.object(local_emb, "LOCAL_EMBEDDINGS_AVAILABLE", True):
            with patch.object(local_emb, "get_embedding_model", return_value=fake_model):
                assert local_emb.generate_embeddings(["a"]) == []


# ===========================================================================
# process_recording_chunks
# ===========================================================================

def test_process_missing_recording(api_emb):
    with app.app_context():
        assert api_emb.process_recording_chunks(999999) is False


def test_process_recording_no_transcription(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription=None)
        assert api_emb.process_recording_chunks(rec.id) is False


def test_process_whitespace_only_chunks_to_empty(api_emb):
    # Non-empty but chunk_transcription yields [] only for falsy input;
    # a short non-empty transcript yields one chunk, so test the genuine
    # "no chunks" branch by patching chunk_transcription to return [].
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="some real text here")
        with patch("src.transcript_chunking.chunk_transcription", return_value=[]):
            assert api_emb.process_recording_chunks(rec.id) is True
        assert TranscriptChunk.query.filter_by(recording_id=rec.id).count() == 0


def test_process_happy_path_creates_chunks(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="hello world, this is content")
        with patch.object(api_emb, "generate_embeddings",
                          side_effect=lambda texts, user_id=None: _fixed_vectors(texts)):
            ok = api_emb.process_recording_chunks(rec.id)
        assert ok is True
        chunks = TranscriptChunk.query.filter_by(recording_id=rec.id).order_by(
            TranscriptChunk.chunk_index).all()
        assert len(chunks) == 1
        assert chunks[0].chunk_index == 0
        assert chunks[0].content
        assert chunks[0].embedding is not None  # serialized blob stored
        assert chunks[0].user_id == user.id


def test_process_multi_chunk(api_emb):
    long_text = ("This is a self contained sentence number one. " * 40).strip()
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription=long_text)
        with patch.object(api_emb, "generate_embeddings",
                          side_effect=lambda texts, user_id=None: _fixed_vectors(texts)):
            ok = api_emb.process_recording_chunks(rec.id)
        assert ok is True
        n = TranscriptChunk.query.filter_by(recording_id=rec.id).count()
        assert n > 1


def test_process_idempotent_replaces_old_chunks(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="first version of the text")
        with patch.object(api_emb, "generate_embeddings",
                          side_effect=lambda texts, user_id=None: _fixed_vectors(texts)):
            assert api_emb.process_recording_chunks(rec.id) is True
            first_count = TranscriptChunk.query.filter_by(recording_id=rec.id).count()
            assert first_count == 1
            # Re-run: old chunks are deleted and replaced (no duplication /
            # accumulation), so the count stays at exactly one.
            assert api_emb.process_recording_chunks(rec.id) is True
            second = TranscriptChunk.query.filter_by(recording_id=rec.id).all()
        assert len(second) == 1
        # The single surviving chunk reflects the (re)generated content.
        assert second[0].content
        assert second[0].chunk_index == 0


def test_process_embedding_failure_rolls_back(api_emb):
    # Pre-seed a chunk, then make embedding generation return [] so the
    # length-mismatch branch rolls back and preserves existing chunks.
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="content that will rechunk")
        with patch.object(api_emb, "generate_embeddings",
                          side_effect=lambda texts, user_id=None: _fixed_vectors(texts)):
            assert api_emb.process_recording_chunks(rec.id) is True
        before = TranscriptChunk.query.filter_by(recording_id=rec.id).all()
        before_ids = {c.id for c in before}
        assert before_ids

        # Now embedding returns empty -> mismatch -> rollback, old chunks kept.
        with patch.object(api_emb, "generate_embeddings",
                          side_effect=lambda texts, user_id=None: []):
            assert api_emb.process_recording_chunks(rec.id) is False
        after_ids = {c.id for c in TranscriptChunk.query.filter_by(recording_id=rec.id)}
        assert after_ids == before_ids  # nothing lost


def test_process_partial_embedding_count_rolls_back(api_emb):
    long_text = ("Independent sentence here for chunking. " * 40).strip()
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription=long_text)
        # Return only one vector regardless of chunk count -> mismatch.
        with patch.object(api_emb, "generate_embeddings",
                          side_effect=lambda texts, user_id=None: _fixed_vectors(texts[:1])):
            assert api_emb.process_recording_chunks(rec.id) is False
        assert TranscriptChunk.query.filter_by(recording_id=rec.id).count() == 0


def test_process_embeds_before_deleting_old_chunks(api_emb):
    # Regression for issue #355: the embeddings call is a slow network
    # round-trip and must run BEFORE the old chunks are deleted, so no
    # write transaction (and SQLite writer lock) is held across it. The
    # old chunks must therefore still be visible at embedding time.
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="original text to index")
        with patch.object(api_emb, "generate_embeddings",
                          side_effect=lambda texts, user_id=None: _fixed_vectors(texts)):
            assert api_emb.process_recording_chunks(rec.id) is True

        seen = {}

        def spy(texts, user_id=None):
            seen["chunks_at_embed_time"] = TranscriptChunk.query.filter_by(
                recording_id=rec.id).count()
            return _fixed_vectors(texts)

        with patch.object(api_emb, "generate_embeddings", side_effect=spy):
            assert api_emb.process_recording_chunks(rec.id) is True
        assert seen["chunks_at_embed_time"] == 1


def test_process_exception_path_returns_false(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="boom text")
        with patch("src.transcript_chunking.chunk_transcription",
                          side_effect=RuntimeError("unexpected")):
            assert api_emb.process_recording_chunks(rec.id) is False


# ===========================================================================
# get_accessible_recording_ids
# ===========================================================================

def test_accessible_ids_none_for_unknown_user(api_emb):
    with app.app_context():
        assert api_emb.get_accessible_recording_ids(8888888) == []


def test_accessible_ids_include_a_received_share_only_while_sharing_is_on(api_emb):
    # A recording of another user that is shared with the user: reachable
    # with internal sharing on, not reachable with it off. The user's own
    # recording is reachable either way.
    with app.app_context():
        sharer = _make_user()
        user = _make_user()
        own = _make_recording(user, transcription="owned")
        received = _make_recording(sharer, transcription="shared with the user")
        db.session.add(InternalShare(recording_id=received.id, owner_id=sharer.id,
                                     shared_with_user_id=user.id))
        db.session.commit()
        with patch("src.app.ENABLE_INTERNAL_SHARING", False):
            sharing_off = api_emb.get_accessible_recording_ids(user.id)
        with patch("src.app.ENABLE_INTERNAL_SHARING", True):
            sharing_on = api_emb.get_accessible_recording_ids(user.id)
        assert own.id in sharing_off
        assert received.id not in sharing_off
        assert own.id in sharing_on
        assert received.id in sharing_on


# ===========================================================================
# basic_text_search_chunks
# ===========================================================================

def _seed_chunks(emb, user, rec, texts):
    for i, t in enumerate(texts):
        c = TranscriptChunk(
            recording_id=rec.id, user_id=user.id, chunk_index=i, content=t,
            embedding=emb.serialize_embedding(np.full(4, float(i + 1), dtype=np.float32)),
        )
        db.session.add(c)
    db.session.commit()


def test_basic_search_no_accessible_recordings(api_emb):
    # Another user's chunk matches the query. A user without recordings must
    # not get it; the owner does (so the chunk is findable at all).
    with app.app_context():
        other = _make_user()
        rec = _make_recording(other, transcription="seed")
        _seed_chunks(api_emb, other, rec, ["the zebraquartz budget review"])
        without_recordings = _make_user()
        assert api_emb.basic_text_search_chunks(without_recordings.id, "zebraquartz") == []
        assert api_emb.basic_text_search_chunks(7777777, "zebraquartz") == []
        found = api_emb.basic_text_search_chunks(other.id, "zebraquartz")
        assert [chunk.content for chunk, _score in found] == ["the zebraquartz budget review"]


def test_basic_search_ranks_by_match_count(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, [
            "the quick brown fox jumps",
            "fox and hound running together quick",
            "completely unrelated weather report",
        ])
        results = api_emb.basic_text_search_chunks(user.id, "quick fox", top_k=5)
        assert results
        # Top result should contain both query words.
        top_chunk, top_score = results[0]
        assert top_score == pytest.approx(1.0)
        assert "fox" in top_chunk.content.lower() and "quick" in top_chunk.content.lower()


def test_basic_search_all_stop_words_fallback(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["is the of an"])
        # Query is entirely stop words; falls back to using them as terms.
        results = api_emb.basic_text_search_chunks(user.id, "is the", top_k=5)
        assert [chunk.content for chunk, _score in results] == ["is the of an"]


def test_basic_search_only_single_char_query_returns_empty(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["a b c d"])
        # All query words are <=1 char -> no usable words -> [].
        results = api_emb.basic_text_search_chunks(user.id, "a b", top_k=5)
        assert results == []


def test_basic_search_recording_id_filter(api_emb):
    with app.app_context():
        user = _make_user()
        rec1 = _make_recording(user, transcription="seed1")
        rec2 = _make_recording(user, transcription="seed2")
        _seed_chunks(api_emb, user, rec1, ["alpha keyword here"])
        _seed_chunks(api_emb, user, rec2, ["alpha keyword elsewhere"])
        results = api_emb.basic_text_search_chunks(
            user.id, "keyword", filters={"recording_ids": [rec1.id]}, top_k=5)
        assert results
        assert all(c.recording_id == rec1.id for c, _ in results)


def test_basic_search_speaker_filter(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed", participants="Alice, Bob")
        _seed_chunks(api_emb, user, rec, ["meeting keyword discussion"])
        results = api_emb.basic_text_search_chunks(
            user.id, "keyword", filters={"speaker_names": ["Alice"]}, top_k=5)
        assert results
        assert all(c.recording_id == rec.id for c, _ in results)


def test_basic_search_percent_and_underscore_are_literal(api_emb):
    # #485: the keyword fallback and its speaker filter match literally
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed", participants="Dana 100%")
        other = _make_recording(user, transcription="seed", participants="Dana 1000")
        _seed_chunks(api_emb, user, rec, ["budget up 50% this year"])
        _seed_chunks(api_emb, user, other, ["budget of 500 units"])
        hits = api_emb.basic_text_search_chunks(user.id, "50%", top_k=5)
        assert [c.recording_id for c, _ in hits] == [rec.id]
        hits = api_emb.basic_text_search_chunks(
            user.id, "budget", filters={"speaker_names": ["Dana 100%"]}, top_k=5)
        assert {c.recording_id for c, _ in hits} == {rec.id}


def test_basic_search_date_filter(api_emb):
    import datetime as _dt
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed",
                              meeting_date=_dt.datetime(2024, 5, 1))
        _seed_chunks(api_emb, user, rec, ["meeting keyword discussion"])
        results = api_emb.basic_text_search_chunks(
            user.id, "keyword",
            filters={
                "date_from": _dt.datetime(2024, 1, 1),
                "date_to": _dt.datetime(2024, 12, 31),
            },
            top_k=5,
        )
        assert results
        assert all(c.recording_id == rec.id for c, _ in results)


def test_basic_search_tag_filter(api_emb):
    from src.models import Tag, RecordingTag
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["tagged keyword content"])
        tag = Tag(name="cov-tag", user_id=user.id)
        db.session.add(tag)
        db.session.commit()
        db.session.add(RecordingTag(recording_id=rec.id, tag_id=tag.id))
        db.session.commit()
        results = api_emb.basic_text_search_chunks(
            user.id, "keyword", filters={"tag_ids": [tag.id]}, top_k=5)
        assert results
        assert all(c.recording_id == rec.id for c, _ in results)


def test_basic_search_exception_returns_empty(api_emb):
    with app.app_context():
        with patch.object(api_emb, "get_accessible_recording_ids",
                          side_effect=RuntimeError("db error")):
            assert api_emb.basic_text_search_chunks(1, "x") == []


@pytest.mark.parametrize("query", [123, True, False, ["budget"], {"query": "budget"}], ids=repr)
def test_basic_search_refuses_a_non_string_query(api_emb, query):
    with app.app_context():
        with pytest.raises(ValueError, match="query must be a string"):
            api_emb.basic_text_search_chunks(1, query)


def test_basic_search_accepts_a_string_query(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["budget review"])
        results = api_emb.basic_text_search_chunks(user.id, "budget")
        assert [chunk.content for chunk, _score in results] == ["budget review"]


# ===========================================================================
# semantic_search_chunks
# ===========================================================================

def test_semantic_api_mode_ranks_by_similarity(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        # Seed chunks with known 4-dim vectors.
        vecs = [
            np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32),  # close to query
            np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32),  # orthogonal
        ]
        for i, v in enumerate(vecs):
            db.session.add(TranscriptChunk(
                recording_id=rec.id, user_id=user.id, chunk_index=i,
                content=f"chunk {i}", embedding=api_emb.serialize_embedding(v)))
        db.session.commit()

        query_vec = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            results = api_emb.semantic_search_chunks(user.id, "find me", top_k=5)
        assert len(results) == 2
        # First chunk (aligned vector) ranks highest.
        assert results[0][0].chunk_index == 0
        assert results[0][1] > results[1][1]


def test_semantic_api_embed_failure_falls_back(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        db.session.add(TranscriptChunk(
            recording_id=rec.id, user_id=user.id, chunk_index=0,
            content="fallback keyword text",
            embedding=api_emb.serialize_embedding(np.ones(4, dtype=np.float32))))
        db.session.commit()
        # API returns nothing -> semantic search falls back to text search.
        with patch.object(api_emb, "_api_embed", return_value=[]):
            results = api_emb.semantic_search_chunks(user.id, "keyword", top_k=5)
        assert results
        assert any("keyword" in ch.content.lower() for ch, _ in results)


def test_semantic_no_accessible_recordings_returns_empty(api_emb):
    with app.app_context():
        query_vec = np.ones(4, dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            assert api_emb.semantic_search_chunks(9999990, "x") == []


def test_semantic_skips_dim_mismatch_chunks(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        # One good 4-dim vector, one stale 8-dim vector.
        db.session.add(TranscriptChunk(
            recording_id=rec.id, user_id=user.id, chunk_index=0, content="good",
            embedding=api_emb.serialize_embedding(np.array([1, 0, 0, 0], dtype=np.float32))))
        db.session.add(TranscriptChunk(
            recording_id=rec.id, user_id=user.id, chunk_index=1, content="stale",
            embedding=api_emb.serialize_embedding(np.ones(8, dtype=np.float32))))
        db.session.commit()
        query_vec = np.array([1, 0, 0, 0], dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            results = api_emb.semantic_search_chunks(user.id, "q", top_k=5)
        # Only the dimension-matching chunk survives.
        assert len(results) == 1
        assert results[0][0].content == "good"


def test_semantic_no_chunks_with_embeddings_returns_empty(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        # Chunk with no embedding at all.
        db.session.add(TranscriptChunk(
            recording_id=rec.id, user_id=user.id, chunk_index=0,
            content="no embedding", embedding=None))
        db.session.commit()
        query_vec = np.ones(4, dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            assert api_emb.semantic_search_chunks(user.id, "q", top_k=5) == []


def test_semantic_top_k_partition_path(api_emb):
    # More chunks than top_k exercises the argpartition branch.
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        for i in range(6):
            v = np.zeros(4, dtype=np.float32)
            v[i % 4] = 1.0
            db.session.add(TranscriptChunk(
                recording_id=rec.id, user_id=user.id, chunk_index=i,
                content=f"c{i}", embedding=api_emb.serialize_embedding(v)))
        db.session.commit()
        query_vec = np.array([1, 0, 0, 0], dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            results = api_emb.semantic_search_chunks(user.id, "q", top_k=2)
        assert len(results) == 2
        # results sorted descending by similarity
        assert results[0][1] >= results[1][1]


def test_semantic_api_mode_recording_id_filter(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        db.session.add(TranscriptChunk(
            recording_id=rec.id, user_id=user.id, chunk_index=0, content="filtered",
            embedding=api_emb.serialize_embedding(np.array([1, 0, 0, 0], dtype=np.float32))))
        db.session.commit()
        query_vec = np.array([1, 0, 0, 0], dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            results = api_emb.semantic_search_chunks(
                user.id, "q", filters={"recording_ids": [rec.id]}, top_k=5)
        assert len(results) == 1
        assert results[0][0].content == "filtered"


def test_semantic_api_mode_tag_filter(api_emb):
    from src.models import Tag, RecordingTag
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        tag = Tag(name="cov-sem-tag", user_id=user.id)
        db.session.add(tag)
        db.session.commit()
        db.session.add(RecordingTag(recording_id=rec.id, tag_id=tag.id))
        db.session.add(TranscriptChunk(
            recording_id=rec.id, user_id=user.id, chunk_index=0, content="tagged",
            embedding=api_emb.serialize_embedding(np.array([1, 0, 0, 0], dtype=np.float32))))
        db.session.commit()
        query_vec = np.array([1, 0, 0, 0], dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            results = api_emb.semantic_search_chunks(
                user.id, "q", filters={"tag_ids": [tag.id]}, top_k=5)
        assert len(results) == 1
        assert results[0][0].content == "tagged"


def test_semantic_api_mode_speaker_filter(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed", participants="Carol")
        db.session.add(TranscriptChunk(
            recording_id=rec.id, user_id=user.id, chunk_index=0, content="spoken",
            embedding=api_emb.serialize_embedding(np.array([1, 0, 0, 0], dtype=np.float32))))
        db.session.commit()
        query_vec = np.array([1, 0, 0, 0], dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            results = api_emb.semantic_search_chunks(
                user.id, "q", filters={"speaker_names": ["Carol"]}, top_k=5)
        assert len(results) == 1
        assert results[0][0].content == "spoken"


def test_semantic_api_mode_date_filter(api_emb):
    import datetime as _dt
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed",
                              meeting_date=_dt.datetime(2023, 6, 1))
        db.session.add(TranscriptChunk(
            recording_id=rec.id, user_id=user.id, chunk_index=0, content="dated",
            embedding=api_emb.serialize_embedding(np.array([1, 0, 0, 0], dtype=np.float32))))
        db.session.commit()
        query_vec = np.array([1, 0, 0, 0], dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            results = api_emb.semantic_search_chunks(
                user.id, "q",
                filters={
                    "date_from": _dt.datetime(2023, 1, 1),
                    "date_to": _dt.datetime(2023, 12, 31),
                },
                top_k=5,
            )
        assert len(results) == 1
        assert results[0][0].content == "dated"


def test_semantic_exception_returns_empty(api_emb):
    with app.app_context():
        with patch.object(api_emb, "_api_embed", side_effect=RuntimeError("boom")):
            assert api_emb.semantic_search_chunks(1, "q") == []


def test_semantic_combined_filters_no_duplicate_join(api_emb):
    """Regression: combining tag + speaker + date filters previously appended a
    second JOIN to Recording, raising an ambiguous-relationship / duplicate-JOIN
    SQL error. They must now coexist."""
    from datetime import datetime as _dt
    from src.models import Tag, RecordingTag
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed",
                              participants="Alice, Bob",
                              meeting_date=_dt(2026, 1, 15))
        tag = Tag(name=f"cov-combo-sem-{os.getpid()}", user_id=user.id)
        db.session.add(tag)
        db.session.commit()
        db.session.add(RecordingTag(recording_id=rec.id, tag_id=tag.id))
        db.session.add(TranscriptChunk(
            recording_id=rec.id, user_id=user.id, chunk_index=0, content="combined",
            embedding=api_emb.serialize_embedding(np.array([1, 0, 0, 0], dtype=np.float32))))
        db.session.commit()
        query_vec = np.array([1, 0, 0, 0], dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            results = api_emb.semantic_search_chunks(
                user.id, "q",
                filters={
                    "tag_ids": [tag.id],
                    "speaker_names": ["Alice"],
                    "date_from": _dt(2025, 1, 1),
                    "date_to": _dt(2027, 1, 1),
                },
                top_k=5)
        assert len(results) == 1
        assert results[0][0].content == "combined"


def test_basic_combined_filters_no_duplicate_join(api_emb):
    """Regression companion for basic_text_search_chunks: all filters at once."""
    from datetime import datetime as _dt
    from src.models import Tag, RecordingTag
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, "the quick brown fox jumps",
                              participants="Alice, Bob",
                              meeting_date=_dt(2026, 1, 15))
        tag = Tag(name=f"cov-combo-basic-{os.getpid()}", user_id=user.id)
        db.session.add(tag)
        db.session.commit()
        db.session.add(RecordingTag(recording_id=rec.id, tag_id=tag.id))
        db.session.commit()
        _seed_chunks(api_emb, user, rec, ["the quick brown fox"])
        results = api_emb.basic_text_search_chunks(
            user.id, "quick fox",
            filters={
                "tag_ids": [tag.id],
                "speaker_names": ["Alice"],
                "date_from": _dt(2025, 1, 1),
                "date_to": _dt(2027, 1, 1),
            },
            top_k=5)
        assert isinstance(results, list)
        assert len(results) >= 1


# ---------------------------------------------------------------------------
# semantic_search_chunks_many: one embedding call, one chunk scan
# ---------------------------------------------------------------------------

@contextmanager
def _count_chunk_selects():
    """Collect the SELECT statements that read the chunk table inside the block."""
    statements = []

    def _before(conn, cursor, statement, parameters, context, executemany):
        text = statement.lower()
        # The table is `transcript_chunk` in both SQLite and PostgreSQL.
        if text.lstrip().startswith("select") and "transcript_chunk" in text:
            statements.append(statement)

    with app.app_context():
        engine = db.engine
    event.listen(engine, "before_cursor_execute", _before)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", _before)


def _merged_pairs(batches):
    """The caller's merge: query order, first score per chunk, then descending."""
    merged = []
    seen = set()
    for batch in batches:
        for chunk, score in batch:
            if chunk.id in seen:
                continue
            seen.add(chunk.id)
            merged.append((chunk.id, score))
    merged.sort(key=lambda pair: pair[1], reverse=True)
    return merged


def test_semantic_many_embeds_every_query_in_one_api_call(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["alpha text", "beta text"])
        queries = ["alpha", "beta", "gamma"]
        vectors = [
            np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32),
            np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32),
            np.array([0.0, 0.0, 1.0, 0.0], dtype=np.float32),
        ]
        with patch.object(api_emb, "_api_embed", return_value=vectors) as embed:
            batches = api_emb.semantic_search_chunks_many(user.id, queries, top_k=5)
    embed.assert_called_once()
    assert embed.call_args.args[0] == queries
    assert embed.call_args.kwargs["user_id"] == user.id
    assert embed.call_args.kwargs["input_type"] == "query"
    assert len(batches) == len(queries)


def test_semantic_many_encodes_every_query_in_one_local_call(api_emb):
    fake_model = MagicMock()
    fake_model.encode.return_value = [
        np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32),
        np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32),
    ]
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["alpha", "beta"])
        with patch.object(api_emb, "USE_API_EMBEDDINGS", False), \
                patch.object(api_emb, "get_embedding_model", return_value=fake_model):
            batches = api_emb.semantic_search_chunks_many(user.id, ["alpha", "beta"], top_k=5)
    fake_model.encode.assert_called_once()
    assert fake_model.encode.call_args.args[0] == ["alpha", "beta"]
    assert len(batches) == 2


def test_semantic_many_scans_the_chunk_table_once(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["one", "two", "three"])
        vectors = [np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)] * 4
        with patch.object(api_emb, "_api_embed", return_value=vectors):
            with _count_chunk_selects() as statements:
                batches = api_emb.semantic_search_chunks_many(
                    user.id, ["one", "two", "three", "four"], top_k=2)
        # One ranking for the four queries, then the chunks found
        assert len(statements) == 2
        assert [len(batch) for batch in batches] == [2, 2, 2, 2]


def test_semantic_many_merges_like_per_query_searches(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        vectors = [
            np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32),
            np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32),
            np.array([0.0, 0.0, 1.0, 0.0], dtype=np.float32),
            np.array([0.2, 0.3, 0.4, 0.5], dtype=np.float32),
            np.array([0.5, 0.5, 0.1, 0.2], dtype=np.float32),
        ]
        for i, v in enumerate(vectors):
            db.session.add(TranscriptChunk(
                recording_id=rec.id, user_id=user.id, chunk_index=i,
                content=f"chunk {i}", embedding=api_emb.serialize_embedding(v)))
        db.session.commit()

        queries = ["first", "second", "third"]
        query_vectors = [
            np.array([1.0, 0.1, 0.0, 0.0], dtype=np.float32),
            np.array([0.1, 1.0, 0.1, 0.0], dtype=np.float32),
            np.array([0.0, 0.1, 1.0, 0.1], dtype=np.float32),
        ]

        def embed_one(texts, **kwargs):
            return [query_vectors[queries.index(texts[0])]]

        per_query = []
        with patch.object(api_emb, "_api_embed", side_effect=embed_one):
            for query in queries:
                per_query.append(api_emb.semantic_search_chunks(user.id, query, top_k=3))
        with patch.object(api_emb, "_api_embed", return_value=query_vectors):
            batches = api_emb.semantic_search_chunks_many(user.id, queries, top_k=3)

    expected = _merged_pairs(per_query)
    actual = _merged_pairs(batches)
    assert [chunk_id for chunk_id, _ in actual] == [chunk_id for chunk_id, _ in expected]
    assert [score for _, score in actual] == pytest.approx([score for _, score in expected])


def test_semantic_many_keyword_fallback_keeps_the_keyword_mode(local_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        db.session.add(TranscriptChunk(recording_id=rec.id, user_id=user.id, chunk_index=0,
                                       content="searchable keyword content"))
        db.session.commit()
        batches = local_emb.semantic_search_chunks_many(
            user.id, ["keyword", "nothing"], top_k=5)
        assert len(batches) == 2
        assert local_emb.search_mode_of(batches[0]) == ("keyword", "embeddings_unavailable")
        assert local_emb.search_mode_of(batches[1]) == ("keyword", "embeddings_unavailable")
        assert batches[0] and batches[0][0][0].content == "searchable keyword content"
        assert batches[1] == []


def test_semantic_many_empty_query_list_returns_empty(api_emb):
    with app.app_context():
        assert api_emb.semantic_search_chunks_many(1, []) == []


@pytest.mark.parametrize("query", [123, True, False, ["budget"], {"query": "budget"}], ids=repr)
def test_semantic_search_refuses_a_non_string_query(api_emb, query):
    with app.app_context():
        with pytest.raises(ValueError, match="query must be a string"):
            api_emb.semantic_search_chunks(1, query)
        with pytest.raises(ValueError, match="query must be a string"):
            api_emb.semantic_search_chunks_many(1, [query])


@pytest.mark.parametrize("queries", [123, True, {"query": "budget"}], ids=repr)
def test_semantic_search_many_refuses_a_non_iterable_queries_value(api_emb, queries):
    with app.app_context():
        with pytest.raises(ValueError, match="queries must be an iterable of strings"):
            api_emb.semantic_search_chunks_many(1, queries)


# ---------------------------------------------------------------------------
# Keyword fallback is reported (#723)
# ---------------------------------------------------------------------------

def test_fallback_reports_keyword_mode(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["the quick brown fox jumps", "quick and nothing else",
                                          "only the word fox appears"])
        with patch.object(api_emb, "_api_embed", return_value=[]):
            results = api_emb.semantic_search_chunks(user.id, "quick fox", top_k=5)
        assert sorted(score for _, score in results) == [0.5, 0.5, 1.0]
        assert api_emb.search_mode_of(results) == ("keyword", "embedding_api_unavailable")


def test_fallback_without_embeddings_reports_its_reason(local_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        db.session.add(TranscriptChunk(recording_id=rec.id, user_id=user.id, chunk_index=0,
                                       content="searchable keyword content"))
        db.session.commit()
        results = local_emb.semantic_search_chunks(user.id, "keyword", top_k=5)
        assert results
        assert local_emb.search_mode_of(results) == ("keyword", "embeddings_unavailable")


def test_semantic_search_with_embeddings_reports_semantic_mode(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        for i, v in enumerate([np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32),
                               np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32)]):
            db.session.add(TranscriptChunk(recording_id=rec.id, user_id=user.id, chunk_index=i,
                                           content=f"chunk {i}", embedding=api_emb.serialize_embedding(v)))
        db.session.commit()
        with patch.object(api_emb, "_api_embed", return_value=[np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)]):
            results = api_emb.semantic_search_chunks(user.id, "find me", top_k=5)
        assert len(results) == 2
        assert results[0][1] > results[1][1]
        assert api_emb.search_mode_of(results) == ("semantic", None)
        # A plain list (an older caller's stub) counts as semantic.
        assert api_emb.search_mode_of([]) == ("semantic", None)


# ---------------------------------------------------------------------------
# Chunk hydration: the parent recording is attached after ranking
# ---------------------------------------------------------------------------

@contextmanager
def _captured_statements():
    """Collect the SQL statements this thread sends to the database."""
    statements = []

    def _before(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(db.engine, "before_cursor_execute", _before)
    try:
        yield statements
    finally:
        event.remove(db.engine, "before_cursor_execute", _before)


def test_semantic_search_does_not_select_parent_transcript(api_emb):
    """The chunk query fetches only chunk columns, never the recording row."""
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["first chunk", "second chunk"])
        user_id = user.id
        db.session.expunge_all()
        query_vec = np.ones(4, dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            with _captured_statements() as statements:
                results = api_emb.semantic_search_chunks(user_id, "anything", top_k=5)
        assert len(results) == 2

    chunk_statements = [s for s in statements if "transcript_chunk" in s.lower()]
    assert chunk_statements, statements
    for statement in chunk_statements:
        lowered = statement.lower()
        # A join to recording would bring the full transcript back, once per
        # chunk, before ranking has even picked the winners.
        assert "recording.transcription" not in lowered
        assert "join recording" not in lowered


def test_semantic_search_attaches_recording_without_lazy_load(api_emb):
    """Every result chunk carries its recording, readable with no SQL."""
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["first chunk", "second chunk"])
        user_id, rec_id = user.id, rec.id
        db.session.expunge_all()
        query_vec = np.ones(4, dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            results = api_emb.semantic_search_chunks(user_id, "anything", top_k=5)
        assert results
        # Detach everything: only values already committed on the instances
        # stay readable, so a lazily loaded relationship would now fail or
        # emit SQL instead of silently resolving from the identity map.
        db.session.expunge_all()
        with _captured_statements() as statements:
            attached = [chunk.recording for chunk, _score in results]
        assert statements == []
        assert all(recording is not None for recording in attached)
        assert [recording.id for recording in attached] == [rec_id for _ in results]


def test_keyword_fallback_results_are_hydrated_without_extra_sql(api_emb):
    """The keyword fallback also returns chunks with their recording attached."""
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["the quick brown fox jumps"])
        user_id, rec_id = user.id, rec.id
        db.session.expunge_all()
        with patch.object(api_emb, "_api_embed", return_value=[]):
            results = api_emb.semantic_search_chunks(user_id, "quick fox", top_k=5)
        assert results
        assert api_emb.search_mode_of(results) == ("keyword", "embedding_api_unavailable")
        db.session.expunge_all()
        with _captured_statements() as statements:
            attached = [chunk.recording for chunk, _score in results]
        assert statements == []
        assert all(recording is not None for recording in attached)
        assert [recording.id for recording in attached] == [rec_id for _ in results]


def test_cooldown_skips_healthy_provider_until_expiry_and_says_so(api_emb, caplog):
    import logging
    import time
    failing = MagicMock()
    failing.embeddings.create.side_effect = Exception("connection timeout")
    healthy = MagicMock()
    healthy.embeddings.create.return_value = MagicMock(data=[MagicMock(embedding=[0.1, 0.2, 0.3, 0.4])], usage=None)
    with app.app_context(), patch.object(api_emb, "_API_EMBED_COOLDOWN_SECONDS", 60), \
            patch.object(api_emb, "_api_embed_down_until", 0.0):
        with patch.object(api_emb, "get_embedding_api_client", return_value=failing):
            assert api_emb._api_embed(["query"]) == []
        assert api_emb._api_embed_down_until > time.time()
        caplog.set_level(logging.WARNING)
        with patch.object(api_emb, "get_embedding_api_client", return_value=healthy):
            assert api_emb._api_embed(["query"]) == []
            assert healthy.embeddings.create.called is False
            assert "Embedding API in failure cooldown" in caplog.text
            api_emb._api_embed_down_until = time.time() - 1
            vectors = api_emb._api_embed(["query"])
        assert len(vectors) == 1
        assert healthy.embeddings.create.called


def test_cooldown_default_is_thirty_seconds(api_emb):
    assert "EMBEDDING_API_COOLDOWN_SECONDS" not in os.environ
    assert api_emb._API_EMBED_COOLDOWN_SECONDS == 30


# ---------------------------------------------------------------------------
# Semantic search read path (PERF-3): SQL access, tag dedupe, deferred content
# ---------------------------------------------------------------------------

def test_semantic_search_keeps_access_in_sql_without_an_id_list(api_emb):
    with app.app_context():
        user = _make_user()
        owner = _make_user()
        own = _make_recording(user, transcription="seed")
        other = _make_recording(owner, transcription="seed")
        _seed_chunks(api_emb, user, own, ["visible keyword text"])
        _seed_chunks(api_emb, owner, other, ["hidden keyword text"])
        query_vec = np.ones(4, dtype=np.float32)
        with patch.object(api_emb, "get_accessible_recording_ids",
                          side_effect=AssertionError("access ids materialized")), \
                patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            semantic = api_emb.semantic_search_chunks(user.id, "q", top_k=5)
            basic = api_emb.basic_text_search_chunks(user.id, "keyword", top_k=5)
        assert [chunk.recording_id for chunk, _score in semantic] == [own.id]
        assert semantic[0][0].content == "visible keyword text"
        assert [chunk.recording_id for chunk, _score in basic] == [own.id]


def test_tag_filter_does_not_duplicate_chunks_for_multiple_tags(api_emb):
    from src.models import RecordingTag, Tag
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["tagged one", "tagged two"])
        tags = [Tag(name=f"cov-multi-{os.getpid()}-{user.id}-{i}", user_id=user.id) for i in range(2)]
        db.session.add_all(tags)
        db.session.commit()
        for tag in tags:
            db.session.add(RecordingTag(recording_id=rec.id, tag_id=tag.id))
        db.session.commit()
        filters = {"tag_ids": [tag.id for tag in tags]}
        query_vec = np.ones(4, dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            semantic = api_emb.semantic_search_chunks(user.id, "q", filters, top_k=5)
        basic = api_emb.basic_text_search_chunks(user.id, "tagged", filters, top_k=5)
        assert len(semantic) == 2
        assert len({chunk.id for chunk, _score in semantic}) == 2
        assert len(basic) == 2
        assert len({chunk.id for chunk, _score in basic}) == 2


def test_semantic_many_leaves_chunk_content_out_of_the_ranking_select(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["one", "two", "three"])
        contents = {chunk.id: chunk.content for chunk in TranscriptChunk.query.all()}
        user_id, rec_id = user.id, rec.id
        db.session.expunge_all()
        query_vec = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            with _captured_statements() as statements:
                batches = api_emb.semantic_search_chunks_many(user_id, ["q"], top_k=1)

        chunk_statements = [
            statement for statement in statements
            if statement.lstrip().lower().startswith("select")
            and "transcript_chunk" in statement.lower()
        ]
        # The ranking, then the top chunk
        assert len(chunk_statements) == 2
        ranking_sql = chunk_statements[0].lower()
        assert "transcript_chunk.embedding" in ranking_sql
        assert "transcript_chunk.content" not in ranking_sql
        chunk, _score = batches[0][0]
        assert chunk.content == contents[chunk.id]
        assert chunk.recording.id == rec_id


def test_single_semantic_search_loads_the_selected_chunk_once(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["first chunk", "second chunk", "third chunk"])
        contents = {chunk.id: chunk.content for chunk in TranscriptChunk.query.all()}
        user_id = user.id
        db.session.expunge_all()
        query_vec = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]):
            with _captured_statements() as statements:
                results = api_emb.semantic_search_chunks(user_id, "q", top_k=1)

        chunk_statements = [
            statement for statement in statements
            if statement.lstrip().lower().startswith("select")
            and "transcript_chunk" in statement.lower()
        ]
        # One ranking select without content, then one select for the top chunk.
        assert len(chunk_statements) == 2
        assert "transcript_chunk.content" not in chunk_statements[0].lower()
        assert "transcript_chunk.content" in chunk_statements[1].lower()
        assert len(results) == 1
        chunk, _score = results[0]
        assert chunk.content == contents[chunk.id]
        db.session.expunge_all()
        with _captured_statements() as statements:
            assert chunk.content == contents[chunk.id]
        assert statements == []


def test_semantic_many_memoizes_duplicate_query_texts_within_a_call(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        alpha = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
        beta = np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32)
        for index, (content, vector) in enumerate((("alpha", alpha), ("beta", beta))):
            db.session.add(TranscriptChunk(
                recording_id=rec.id, user_id=user.id, chunk_index=index,
                content=content, embedding=api_emb.serialize_embedding(vector)))
        db.session.commit()
        with patch.object(api_emb, "_api_embed", return_value=[alpha, beta]) as embed:
            batches = api_emb.semantic_search_chunks_many(
                user.id, ["same", "same", "other"], top_k=1)
        db.session.expunge_all()
    embed.assert_called_once()
    assert embed.call_args.args[0] == ["same", "other"]
    assert len(batches) == 3
    assert [chunk.content for batch in batches for chunk, _score in batch] == [
        "alpha", "alpha", "beta"]


def test_query_embedding_cache_is_scoped_to_its_context_and_configuration(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["alpha text"])
        query_vec = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
        cache = {}
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]) as embed:
            with api_emb.query_embedding_cache(cache):
                first = api_emb.semantic_search_chunks(user.id, "same query", top_k=1)
                second = api_emb.semantic_search_chunks(user.id, "same query", top_k=1)
            assert embed.call_count == 1
            assert first[0][0].id == second[0][0].id
            assert set(cache) == {
                (True, api_emb.EMBEDDING_IDENTIFIER, api_emb.EMBEDDING_DIMENSIONS, "same query")
            }
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]) as embed_outside:
            api_emb.semantic_search_chunks(user.id, "same query", top_k=1)
        assert embed_outside.call_count == 1


def test_query_embedding_cache_keeps_no_failed_vector(api_emb):
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["alpha text"])
        query_vec = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
        cache = {}
        with api_emb.query_embedding_cache(cache):
            with patch.object(api_emb, "_api_embed", return_value=[]):
                failed = api_emb.semantic_search_chunks(user.id, "retry query", top_k=1)
            assert api_emb.search_mode_of(failed) == ("keyword", "embedding_api_unavailable")
            assert cache == {}
            with patch.object(api_emb, "_api_embed", return_value=[query_vec]) as embed:
                worked = api_emb.semantic_search_chunks(user.id, "retry query", top_k=1)
            assert embed.call_count == 1
            assert api_emb.search_mode_of(worked) == ("semantic", None)
            assert len(cache) == 1


def test_inquire_tool_reuses_query_embeddings_across_calls(api_emb):
    from src.services.inquire_tools import ToolContext, tool_search_transcripts
    with app.app_context():
        user = _make_user()
        rec = _make_recording(user, transcription="seed")
        _seed_chunks(api_emb, user, rec, ["budget freeze"])
        ctx = ToolContext(user.id, {}, {rec.id}, {"transcripts": True})
        query_vec = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
        with patch.object(api_emb, "_api_embed", return_value=[query_vec]) as embed:
            first = tool_search_transcripts(ctx, {"query": "budget", "mode": "semantic"})
            second = tool_search_transcripts(ctx, {"query": "budget", "mode": "semantic"})
    assert embed.call_count == 1
    assert first["result_count"] == 1 == second["result_count"]
    assert first["results"][0]["snippet"] == "budget freeze"
