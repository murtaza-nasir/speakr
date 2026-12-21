"""
Embedding generation and semantic search services.
"""

import os
import re
import threading
import time
import random
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlsplit
import numpy as np
from flask import current_app
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import defer
from sqlalchemy.orm.attributes import set_committed_value

try:
    from sentence_transformers import SentenceTransformer
    from sklearn.metrics.pairwise import cosine_similarity
    LOCAL_EMBEDDINGS_AVAILABLE = True
except ImportError:
    LOCAL_EMBEDDINGS_AVAILABLE = False
    SentenceTransformer = None  # type: ignore
    cosine_similarity = None

# sklearn's cosine_similarity may be available even when sentence-transformers
# is not (e.g., the lite image with API-mode embeddings). Try to import it
# independently so semantic search can still run on API-generated vectors.
if cosine_similarity is None:
    try:
        from sklearn.metrics.pairwise import cosine_similarity  # type: ignore
    except ImportError:
        cosine_similarity = None

from src.database import db
from src.models import Recording, TranscriptChunk, RecordingTag
from src.services.recording_scope import (  # noqa: F401 - get_accessible_recording_ids is re-exported
    get_accessible_recording_ids, scope_condition)
from src.utils.search import text_contains
from src.utils.error_text import describe_error
from src.utils.secret_env import secret_from_env


# Embedding model used to generate semantic-search vectors. By default Speakr
# loads sentence-transformers locally; setting EMBEDDING_BASE_URL switches to
# an OpenAI-compatible HTTP endpoint (vLLM, OpenRouter, OpenAI directly, etc.)
# and the same EMBEDDING_MODEL value is sent as the model name in requests.
# Changing the model or the endpoint after chunks are already embedded will
# produce a dimensionality / semantic-space mismatch; see the startup warning
# in src/init_db.py and the docs for guidance.
EMBEDDING_MODEL = os.environ.get('EMBEDDING_MODEL', 'all-MiniLM-L6-v2').strip() or 'all-MiniLM-L6-v2'
EMBEDDING_BASE_URL = os.environ.get('EMBEDDING_BASE_URL', '').strip()
EMBEDDING_API_KEY = secret_from_env('EMBEDDING_API_KEY').strip()
_dim_raw = os.environ.get('EMBEDDING_DIMENSIONS', '').strip()
try:
    EMBEDDING_DIMENSIONS = int(_dim_raw) if _dim_raw else None
except (TypeError, ValueError):
    EMBEDDING_DIMENSIONS = None

# When EMBEDDING_BASE_URL is set, embeddings are produced via an OpenAI-
# compatible /v1/embeddings call rather than locally.
USE_API_EMBEDDINGS = bool(EMBEDDING_BASE_URL)
# Match the official host, never a substring in a path or lookalike domain.
_USE_VOYAGE_API = urlsplit(EMBEDDING_BASE_URL).hostname == "api.voyageai.com"

# Identifier persisted to system_setting so the dimensionality compatibility
# check covers both "model changed" and "provider changed" scenarios.
EMBEDDING_IDENTIFIER = f"{EMBEDDING_BASE_URL or 'local'}::{EMBEDDING_MODEL}"

# True when at least one embedding path can produce vectors. The legacy name
# EMBEDDINGS_AVAILABLE is preserved for callers that import it elsewhere.
EMBEDDINGS_AVAILABLE = LOCAL_EMBEDDINGS_AVAILABLE or (USE_API_EMBEDDINGS and cosine_similarity is not None)

# Initialize embedding model (lazy loading)
_embedding_model = None
_embedding_api_client = None
_embedding_client_lock = threading.Lock()



def get_embedding_model():
    """Get or initialize the local sentence transformer model.

    Returns None when running in API mode or when sentence-transformers is
    not installed.
    """
    global _embedding_model

    if USE_API_EMBEDDINGS or not LOCAL_EMBEDDINGS_AVAILABLE:
        return None

    if _embedding_model is None:
        try:
            _embedding_model = SentenceTransformer(EMBEDDING_MODEL)
            current_app.logger.info(f"Embedding model loaded successfully: {EMBEDDING_MODEL}")
        except Exception as e:
            current_app.logger.error(f"Failed to load embedding model {EMBEDDING_MODEL!r}: {e}")
            return None
    return _embedding_model


def get_embedding_api_client():
    """Get or initialize the OpenAI-compatible embeddings API client.

    Returns None when API mode is disabled or the openai package is missing.
    """
    global _embedding_api_client

    if not USE_API_EMBEDDINGS:
        return None

    if _embedding_api_client is None:
        # Double-checked: concurrent first calls build the client once.
        with _embedding_client_lock:
            if _embedding_api_client is None:
                try:
                    from openai import OpenAI
                    from src.services.llm import llm_timeout, LLM_MAX_RETRIES, http_client_no_proxy
                    _embedding_api_client = OpenAI(
                        api_key=EMBEDDING_API_KEY or "not-needed",
                        base_url=EMBEDDING_BASE_URL,
                        http_client=http_client_no_proxy,
                        timeout=llm_timeout,
                        max_retries=LLM_MAX_RETRIES,
                    )
                    current_app.logger.info(
                        f"Embedding API client initialized: base_url={EMBEDDING_BASE_URL}, model={EMBEDDING_MODEL}"
                    )
                except Exception as e:
                    current_app.logger.error(f"Failed to initialize embedding API client: {e}")
                    return None
    return _embedding_api_client


_API_EMBED_MAX_ATTEMPTS = int(os.environ.get('EMBEDDING_API_MAX_RETRIES', '3'))
# After a full retry cycle fails, skip the embedding API for this long so
# every search doesn't pay the retry latency while the provider is down.
# Searches use keyword matching in the meantime and say so (#723), so the
# window is short: a provider that is back is used again after 30 s.
_API_EMBED_COOLDOWN_SECONDS = int(os.environ.get('EMBEDDING_API_COOLDOWN_SECONDS', '30'))
_api_embed_down_until = 0.0
# The cooldown timestamp and the dimensions flag below are process-global and
# written from concurrent searches/indexing; every read and write goes
# through the helpers under this lock.
_api_embed_state_lock = threading.Lock()


def _api_embed_cooldown_until():
    with _api_embed_state_lock:
        return float(_api_embed_down_until)


def _set_api_embed_cooldown(seconds_from_now):
    """Arm the failure cooldown for `seconds_from_now`; 0 clears it."""
    global _api_embed_down_until
    with _api_embed_state_lock:
        _api_embed_down_until = time.time() + seconds_from_now if seconds_from_now else 0.0
_API_EMBED_BASE_BACKOFF_SECONDS = float(os.environ.get('EMBEDDING_API_BACKOFF_SECONDS', '1.5'))

# Substrings of error messages that suggest the failure is transient and
# worth retrying. Auth and model-not-found errors do not match and fail fast.
_TRANSIENT_ERROR_HINTS = (
    'timeout', 'timed out', 'connection', 'connect',
    'rate limit', 'rate_limit', 'too many requests', '429',
    '500', '502', '503', '504',
    'temporarily unavailable', 'service unavailable',
    'overloaded', 'try again',
)


def _is_transient_embedding_error(exc):
    """Decide whether an embedding-API error is worth retrying."""
    msg = str(exc).lower()
    return any(hint in msg for hint in _TRANSIENT_ERROR_HINTS)


# Set to True the first time the provider rejects the 'dimensions' parameter
# (models without Matryoshka support, e.g. BAAI/bge-m3, return a 400). Later
# calls then omit the parameter instead of failing the whole pipeline. Probing
# the provider beats a hardcoded list of dimension-capable model names, which
# would silently disable a setting that newer models do support.
_dimensions_rejected = False


def _dimensions_rejected_now():
    with _api_embed_state_lock:
        return bool(_dimensions_rejected)


def _mark_dimensions_rejected():
    global _dimensions_rejected
    with _api_embed_state_lock:
        _dimensions_rejected = True


def _is_dimensions_rejection(exc):
    """True when the error looks like the model rejecting the 'dimensions' kwarg."""
    return 'dimension' in str(exc).lower()


def _api_embed(texts, user_id=None, input_type="document"):
    """Call the OpenAI-compatible embeddings endpoint and return numpy vectors.

    Retries on transient errors (rate limits, timeouts, 5xx, connection
    blips) with exponential backoff. Auth or model-not-found errors fail
    fast since retrying will not help. On permanent failure, returns an
    empty list so callers see a clear sentinel; ``process_recording_chunks``
    treats a length mismatch between input and output as a failure and
    rolls back, so the recording's existing chunks are preserved instead
    of being silently deleted with nothing inserted in their place.

    Retry parameters are tunable via ``EMBEDDING_API_MAX_RETRIES`` (default
    3) and ``EMBEDDING_API_BACKOFF_SECONDS`` (default 1.5).

    When ``user_id`` is provided and the response includes a ``usage``
    block, record the call against the daily token-usage aggregate.
    """
    client = get_embedding_api_client()
    if client is None or not texts:
        return []

    # Batch large inputs: providers cap the number of inputs per embeddings
    # request (Gemini far lower than OpenAI), and a long recording can have
    # hundreds of chunks. All-or-nothing semantics are preserved: any failed
    # batch fails the whole call so callers keep their existing chunks.
    batch_size = max(1, int(os.environ.get('EMBEDDING_API_BATCH_SIZE', '96')))
    if len(texts) > batch_size:
        out = []
        for i in range(0, len(texts), batch_size):
            part = _api_embed(texts[i:i + batch_size], user_id=user_id, input_type=input_type)
            if len(part) != len(texts[i:i + batch_size]):
                return []
            out.extend(part)
        return out

    # Circuit breaker: after a full retry cycle fails, skip the API entirely
    # for a cooldown window instead of burning ~9s of retries on every call
    # (searches fall back to keyword matching immediately; indexing fails
    # fast with the usual empty-list sentinel and is retried later).
    down_until = _api_embed_cooldown_until()
    if time.time() < down_until:
        current_app.logger.warning(
            f"Embedding API in failure cooldown for {down_until - time.time():.0f} s more; "
            "skipping the call, searches use keyword matching")
        return []

    if _USE_VOYAGE_API:
        # Voyage accepts null/base64, not OpenAI's "float". Explicit null
        # requests JSON floats and prevents the SDK's implicit base64 path.
        extra_body = {'input_type': input_type}
        if EMBEDDING_DIMENSIONS is not None:
            extra_body['output_dimension'] = EMBEDDING_DIMENSIONS
        kwargs = {'input': texts, 'model': EMBEDDING_MODEL,
                  'encoding_format': None, 'extra_body': extra_body}
    else:
        # Explicit floats also work with providers that cannot emit base64.
        kwargs = {'input': texts, 'model': EMBEDDING_MODEL, 'encoding_format': 'float'}
        if EMBEDDING_DIMENSIONS is not None and not _dimensions_rejected_now():
            kwargs['dimensions'] = EMBEDDING_DIMENSIONS

    last_exc = None
    for attempt in range(1, _API_EMBED_MAX_ATTEMPTS + 1):
        try:
            response = client.embeddings.create(**kwargs)

            if user_id is not None and getattr(response, 'usage', None) is not None:
                try:
                    usage = response.usage
                    # Pydantic v2 stores non-schema fields under model_extra;
                    # fall back to attribute access for SDKs that surface them
                    # directly.
                    extras = getattr(usage, 'model_extra', None) or {}
                    prompt_tokens = getattr(usage, 'prompt_tokens', 0) or 0
                    total_tokens = getattr(usage, 'total_tokens', prompt_tokens) or prompt_tokens
                    cost = extras.get('cost') if 'cost' in extras else getattr(usage, 'cost', None)
                    from src.services.token_tracking import token_tracker
                    token_tracker.record_usage(
                        user_id=user_id,
                        operation_type='embedding',
                        prompt_tokens=int(prompt_tokens),
                        completion_tokens=0,
                        total_tokens=int(total_tokens),
                        model_name=EMBEDDING_MODEL,
                        cost=float(cost) if cost is not None else None,
                    )
                except Exception as track_err:
                    current_app.logger.warning(f"Failed to record embedding usage: {track_err}")

            _set_api_embed_cooldown(0.0)
            return [np.array(d.embedding, dtype=np.float32) for d in response.data]

        except Exception as e:
            last_exc = e
            if 'dimensions' in kwargs and _is_dimensions_rejection(e):
                _mark_dimensions_rejected()
                kwargs.pop('dimensions')
                current_app.logger.warning(
                    f"Embedding model '{EMBEDDING_MODEL}' rejected the 'dimensions' "
                    f"parameter (EMBEDDING_DIMENSIONS={EMBEDDING_DIMENSIONS}): {describe_error(e)}. "
                    "Retrying without it; the setting will be ignored for the rest "
                    "of this process."
                )
                continue
            transient = _is_transient_embedding_error(e)
            if not transient or attempt == _API_EMBED_MAX_ATTEMPTS:
                current_app.logger.error(
                    f"Embedding API call failed (attempt {attempt}/{_API_EMBED_MAX_ATTEMPTS}, "
                    f"transient={transient}): {describe_error(e)}"
                )
                current_app.logger.debug(f"Embedding API call failed: full error text: {e}")
                _set_api_embed_cooldown(_API_EMBED_COOLDOWN_SECONDS)
                return []
            # Exponential backoff with light jitter so concurrent retries
            # do not all hit the provider at the same instant.
            backoff = _API_EMBED_BASE_BACKOFF_SECONDS * (2 ** (attempt - 1))
            backoff *= 0.85 + 0.3 * random.random()
            current_app.logger.warning(
                f"Embedding API transient error (attempt {attempt}/{_API_EMBED_MAX_ATTEMPTS}), "
                f"retrying in {backoff:.1f}s: {describe_error(e)}"
            )
            current_app.logger.debug(f"Embedding API transient error: full error text: {e}")
            time.sleep(backoff)

    # Loop exhausted without returning a result.
    current_app.logger.error(f"Embedding API call exhausted retries: {last_exc}")
    return []


# Re-exported for backwards compatibility with callers and tests that import
# these helpers from the embeddings module.
from src.transcript_chunking import (
    chunk_transcript_segments,
    chunk_transcription as chunk_transcription,
)


def generate_embeddings(texts, user_id=None):
    """
    Generate embeddings for a list of texts.

    Routes through the OpenAI-compatible API when EMBEDDING_BASE_URL is set;
    otherwise uses the locally loaded sentence-transformers model.

    Args:
        texts (list): List of text strings
        user_id (int, optional): User to attribute the API call to for token
            and cost tracking. Local-mode calls do not consume billable usage
            and ignore this argument.

    Returns:
        list: List of embedding vectors as numpy arrays, or empty list if no
        embedding path is available.
    """
    if not texts:
        return []

    if USE_API_EMBEDDINGS:
        return _api_embed(texts, user_id=user_id)

    if not LOCAL_EMBEDDINGS_AVAILABLE:
        current_app.logger.warning("Embeddings not available - skipping embedding generation")
        return []

    model = get_embedding_model()
    if not model:
        return []

    try:
        embeddings = model.encode(texts)
        return [embedding.astype(np.float32) for embedding in embeddings]
    except Exception as e:
        current_app.logger.error(f"Error generating embeddings: {e}")
        return []



def serialize_embedding(embedding):
    """Convert numpy array to binary for database storage."""
    if embedding is None or not EMBEDDINGS_AVAILABLE:
        return None
    return embedding.tobytes()



def deserialize_embedding(binary_data):
    """Convert binary data back to numpy array."""
    if binary_data is None or not EMBEDDINGS_AVAILABLE:
        return None
    return np.frombuffer(binary_data, dtype=np.float32)


def process_recording_chunks(recording_id):
    """
    Process a recording by creating chunks and generating embeddings.

    Returns True on full success, False on any failure including the case
    where embedding generation returned fewer vectors than there were
    chunks. Embeddings are generated before the old chunks are deleted, so
    a failure leaves the recording's existing chunks intact and never holds
    a database write lock across the (potentially slow) embedding API call.
    """
    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not recording.transcription:
            return False
        # Tells this recording from a later upload that received its id.
        loaded_created_at = recording.created_at
        if recording.user_id is None:
            # A recording whose owner was removed: transcript_chunk.user_id
            # is required, so its chunks cannot be stored (#683). Nothing
            # is wrong to retry, so this is not a failure.
            current_app.logger.info(f"Recording {recording_id} has no owner; no Inquire chunks are built for it")
            return True

        # Create chunks and generate their embeddings BEFORE touching the
        # transcript_chunk table. The embeddings call is a network round-trip
        # that can take 30+ seconds against a cold local model; running it
        # inside an open write transaction held SQLite's single writer lock
        # for the whole duration and starved concurrent writers such as the
        # summarize-job enqueue (issue #355). Doing the slow work first keeps
        # the delete + insert + commit window down to milliseconds.
        chunks = chunk_transcript_segments(recording.transcription)

        if not chunks:
            TranscriptChunk.query.filter_by(recording_id=recording_id).delete()
            db.session.commit()
            return True

        if EMBEDDINGS_AVAILABLE:
            # Generate embeddings (recording owner gets billed for API-mode usage)
            embeddings = generate_embeddings([c['text'] for c in chunks], user_id=recording.user_id)
        else:
            # No embedding backend: the chunks are stored without vectors for
            # the keyword search Inquire uses then (#563).
            embeddings = [None] * len(chunks)

        # Verify we got one embedding per chunk. _api_embed returns [] on
        # exhausted retries, and a partial provider response could return
        # fewer than expected. Either case is a failure; the recording's
        # existing chunks are untouched so the admin retry pass (or a later
        # Re-embed all) can try again.
        if len(embeddings) != len(chunks):
            current_app.logger.error(
                f"Embedding generation returned {len(embeddings)} vectors for "
                f"{len(chunks)} chunks on recording {recording_id}; keeping "
                f"existing chunks."
            )
            return False

        # Swap the chunks in one short transaction: the delete is staged and
        # only the final commit makes it permanent, so a failure here still
        # rolls back to the old chunks.
        TranscriptChunk.query.filter_by(recording_id=recording_id).delete()
        for i, (chunk_data, embedding) in enumerate(zip(chunks, embeddings)):
            chunk = TranscriptChunk(
                recording_id=recording_id,
                user_id=recording.user_id,
                chunk_index=i,
                content=chunk_data['text'],
                speaker_name=(chunk_data['speaker_name'] or None) and chunk_data['speaker_name'][:100],
                start_time=chunk_data['start_time'],
                end_time=chunk_data['end_time'],
                embedding=serialize_embedding(embedding) if embedding is not None else None
            )
            db.session.add(chunk)

        from src.tasks.processing import RecordingDeletedDuringJob, _check_recording_before_commit
        try:
            _check_recording_before_commit(recording_id, loaded_created_at)
        except RecordingDeletedDuringJob:
            current_app.logger.info(
                f"Recording {recording_id} was deleted while its chunks were built; they are dropped")
            return False
        db.session.commit()
        if EMBEDDINGS_AVAILABLE:
            current_app.logger.info(f"Created {len(chunks)} chunks for recording {recording_id}")
        else:
            current_app.logger.info(f"Created {len(chunks)} chunks without embeddings for recording {recording_id}")
        return True

    except Exception as e:
        current_app.logger.error(f"Error processing chunks for recording {recording_id}: {e}")
        db.session.rollback()
        return False



def _attach_recordings(scored_chunks):
    """Load the recordings of the returned chunks in one query.

    Ranking needs only the chunk columns. Joining the parent recording would
    repeat its full row, transcript included, once per chunk, so the
    recordings of the chunks that survive ranking are fetched separately and
    attached without marking the chunk as modified.
    """
    recording_ids = {chunk.recording_id for chunk, _score in scored_chunks if chunk is not None}
    if not recording_ids:
        return scored_chunks
    recordings = {
        recording.id: recording
        for recording in Recording.query.filter(Recording.id.in_(recording_ids)).all()
    }
    for chunk, _score in scored_chunks:
        if chunk is not None:
            set_committed_value(chunk, 'recording', recordings.get(chunk.recording_id))
    return scored_chunks


def _searchable_chunks_query(user_id, filters=None):
    """The chunk query over every recording the user may search, with `filters` applied.

    Returns None when no tag id of the tag filter names a tag the user can
    see. Callers add the embedding-presence condition they need; the text
    fallback does not.
    """
    # The access rule stays in SQL as a subquery, so a large library does not
    # materialize every accessible recording id into a Python list first.
    accessible_recordings = db.session.query(Recording.id).filter(
        scope_condition(user_id, 'all')
    )
    chunks_query = TranscriptChunk.query.filter(
        TranscriptChunk.recording_id.in_(accessible_recordings)
    )

    # Apply filters if provided. Speaker and date filters need a join to
    # Recording; join it at most once. Tags and folders use subqueries on
    # recording_id so multiple labels cannot duplicate chunk rows.
    if filters:
        if (filters.get('speaker_names')
                or filters.get('date_from') or filters.get('date_to')):
            chunks_query = chunks_query.join(Recording)

        # A tag or folder id that names a label the user cannot see matches
        # nothing (src/services/library_labels.py), so a label of another
        # user cannot be probed through a recording that user shared.
        if filters.get('tag_ids'):
            from src.services.library_labels import visible_tag_ids
            tag_ids = sorted(visible_tag_ids(user_id, filters['tag_ids']))
            if not tag_ids:
                return None
            tagged_recordings = db.session.query(RecordingTag.recording_id).filter(
                RecordingTag.tag_id.in_(tag_ids)
            )
            chunks_query = chunks_query.filter(
                TranscriptChunk.recording_id.in_(tagged_recordings)
            )

        if filters.get('folder_ids'):
            from src.services.library_labels import visible_folder_condition
            # A subquery, so that no second join to Recording is needed (#428)
            chunks_query = chunks_query.filter(TranscriptChunk.recording_id.in_(
                db.session.query(Recording.id).filter(
                    Recording.folder_id.in_(filters['folder_ids']),
                    visible_folder_condition(user_id))))

        if filters.get('speaker_names'):
            # Filter by the participants field on the recording.
            speaker_conditions = [
                text_contains(Recording.participants, speaker_name)
                for speaker_name in filters['speaker_names']
            ]
            chunks_query = chunks_query.filter(db.or_(*speaker_conditions))
            current_app.logger.info(f"Applied speaker filter for {len(filters['speaker_names'])} speakers")
            current_app.logger.debug(f"Speaker filter names: {filters['speaker_names']}")

        if filters.get('recording_ids'):
            chunks_query = chunks_query.filter(
                TranscriptChunk.recording_id.in_(filters['recording_ids'])
            )

        if filters.get('date_from') or filters.get('date_to'):
            # Local calendar days of the user, as UTC bounds; date_to is
            # inclusive (it used to drop the last day, #412).
            from src.utils.timezones import local_date_bounds, user_timezone_by_id
            _start, _end = local_date_bounds(filters.get('date_from'), filters.get('date_to'),
                                             user_timezone_by_id(user_id))
            if _start is not None:
                chunks_query = chunks_query.filter(Recording.meeting_date >= _start)
            if _end is not None:
                chunks_query = chunks_query.filter(Recording.meeting_date < _end)

    return chunks_query


def basic_text_search_chunks(user_id, query, filters=None, top_k=5):
    """
    Basic text search fallback when embeddings are not available.
    Uses simple text matching instead of semantic search.
    Searches across user's own recordings and recordings shared with them.
    """
    if not isinstance(query, str):
        raise ValueError("query must be a string")
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        # A negative index would widen the result to the whole library (#628)
        raise ValueError("top_k must be a positive integer")
    try:
        chunks_query = _searchable_chunks_query(user_id, filters)
        if chunks_query is None:
            return []

        # Text search - filter stop words and rank by match count
        stop_words = {'a', 'an', 'the', 'is', 'are', 'was', 'were', 'be', 'been',
                       'being', 'have', 'has', 'had', 'do', 'does', 'did', 'will',
                       'would', 'could', 'should', 'may', 'might', 'shall', 'can',
                       'to', 'of', 'in', 'for', 'on', 'with', 'at', 'by', 'from',
                       'up', 'about', 'into', 'through', 'during', 'before', 'after',
                       'and', 'but', 'or', 'nor', 'not', 'so', 'yet', 'both',
                       'it', 'its', 'this', 'that', 'these', 'those', 'what', 'which',
                       'who', 'whom', 'how', 'when', 'where', 'why',
                       'i', 'me', 'my', 'we', 'our', 'you', 'your', 'he', 'she',
                       'his', 'her', 'they', 'them', 'their'}

        query_words = [w for w in query.lower().split() if w not in stop_words and len(w) > 1]

        if not query_words:
            # If all words were stop words, fall back to using original query words
            query_words = [w for w in query.lower().split() if len(w) > 1]

        if query_words:
            from sqlalchemy import or_, case

            # Filter: match ANY keyword (OR) to get candidates
            text_conditions = []
            for word in query_words:
                text_conditions.append(text_contains(TranscriptChunk.content, word))
            chunks_query = chunks_query.filter(or_(*text_conditions))

            # Rank IN SQL before limiting. The previous code applied
            # LIMIT before any ranking, so with a common word in the query
            # ("rate", "team") the candidate set filled up with arbitrary
            # low-id chunks and the actually-relevant chunks never entered
            # the ranking at all. Score = number of matched words, with the
            # full phrase counting double so exact-phrase hits always
            # outrank scattered single-word matches.
            score_expr = sum(
                case((text_contains(TranscriptChunk.content, word), 1), else_=0)
                for word in query_words
            )
            phrase = query.lower().strip()
            if len(query_words) > 1 and len(phrase) >= 5:
                score_expr = score_expr + case(
                    (text_contains(TranscriptChunk.content, phrase), len(query_words)),
                    else_=0,
                )
            chunks = (chunks_query
                      .order_by(score_expr.desc(), TranscriptChunk.id.desc())
                      .limit(top_k * 5)
                      .all())

            # Refine in Python over the now well-chosen candidates: exact
            # word-boundary matches beat substring matches ("rate" inside
            # "separate"), and phrase presence keeps its bonus.
            scored_chunks = []
            for chunk in chunks:
                content_lower = chunk.content.lower()
                match_count = 0.0
                for word in query_words:
                    if re.search(r'\b' + re.escape(word) + r'\b', content_lower):
                        match_count += 1.0
                    elif word in content_lower:
                        match_count += 0.5
                if len(query_words) > 1 and phrase in content_lower:
                    match_count += len(query_words)
                # Full word-boundary matches on every word score 1.0; the
                # phrase bonus only breaks ties above, capped back to 1.0.
                score = min(match_count / len(query_words), 1.0)
                scored_chunks.append((chunk, score))

            # Sort by score descending, take top_k
            scored_chunks.sort(key=lambda x: x[1], reverse=True)
            return _attach_recordings(scored_chunks[:top_k])

        # No usable query words
        return []
        
    except Exception as e:
        current_app.logger.error(f"Error in basic text search: {e}")
        return []



# The search modes of semantic_search_chunks() (#723).
SEARCH_MODE_SEMANTIC = 'semantic'
SEARCH_MODE_KEYWORD = 'keyword'


class SearchResults(list):
    """The (chunk, score) pairs of a search, with the mode that produced them (#723).

    search_mode is 'keyword' when semantic_search_chunks() fell back to
    keyword matching; the scores are then keyword match ratios, not cosine
    similarities, and reason says why.
    """

    def __init__(self, pairs=(), search_mode=SEARCH_MODE_SEMANTIC, reason=None):
        super().__init__(pairs)
        self.search_mode = search_mode
        self.reason = reason


def search_mode_of(results):
    """(search_mode, reason) of a result of semantic_search_chunks(); a plain list counts as semantic."""
    return getattr(results, 'search_mode', SEARCH_MODE_SEMANTIC), getattr(results, 'reason', None)


def _top_k_order(similarities, top_k):
    """Indices of the top_k highest similarities, highest first."""
    # Top-k via argpartition is faster than a full sort for large N.
    if top_k >= len(similarities):
        return np.argsort(-similarities)
    top_idx = np.argpartition(-similarities, top_k)[:top_k]
    return top_idx[np.argsort(-similarities[top_idx])]


def _chunk_vectors(chunks, expected_dim):
    """Deserialize the vectors behind `chunks`, dropping stale or unreadable ones.

    Returns (kept_chunks, matrix). The matrix stacks the kept vectors and is
    None when nothing usable remains.
    """
    kept_chunks = []
    kept_vectors = []
    skipped_dim_mismatch = 0
    for chunk in chunks:
        if chunk.embedding is None:
            continue
        try:
            v = deserialize_embedding(chunk.embedding)
        except Exception as e:
            current_app.logger.warning(f"Error deserialising chunk {chunk.id}: {e}")
            continue
        if v is None:
            continue
        if v.shape[0] != expected_dim:
            # Stale vector from a previous embedding configuration.
            # Skip silently in batch rather than warning per chunk so a
            # large library cannot flood the log on every search.
            skipped_dim_mismatch += 1
            continue
        kept_chunks.append(chunk)
        kept_vectors.append(v)

    if skipped_dim_mismatch:
        current_app.logger.warning(
            f"Skipped {skipped_dim_mismatch} chunks with mismatched "
            f"embedding dimensions (expected {expected_dim}). Run "
            f"Re-embed all to refresh them."
        )

    if not kept_vectors:
        return kept_chunks, None
    # Fill one contiguous matrix instead of vstack() copying every row again.
    matrix = np.empty((len(kept_vectors), int(expected_dim)), dtype=np.float32)
    for row_index, vector in enumerate(kept_vectors):
        matrix[row_index] = vector
    return kept_chunks, matrix


# Per-run memoization of query embeddings. The value lives in a ContextVar
# and is only set by query_embedding_cache(), so it never leaks across
# requests, threads or worker processes and is discarded when the run ends.
_QUERY_EMBEDDING_CACHE = ContextVar('speakr_query_embedding_cache', default=None)


@contextmanager
def query_embedding_cache(cache=None):
    """Share query embeddings across searches of one Inquire run.

    The cache is scoped to this context and its dict, keyed by the embedding
    configuration and the query text. Callers create one dict per request or
    agent run and pass it here around each search so repeated queries do not
    call the embedding provider again. A fresh dict is used when None.
    """
    if cache is None:
        cache = {}
    token = _QUERY_EMBEDDING_CACHE.set(cache)
    try:
        yield cache
    finally:
        _QUERY_EMBEDDING_CACHE.reset(token)


def _embedding_cache_key(query):
    """Cache key for a query vector under the current embedding configuration."""
    return (bool(USE_API_EMBEDDINGS), EMBEDDING_IDENTIFIER, EMBEDDING_DIMENSIONS, query)


def prefetch_chunk_content(results):
    """Load the deferred content of returned chunks in one query.

    The ranking query defers TranscriptChunk.content so chunks outside the
    top-k are never read. This fills the content of the chunks that survived
    for every result batch, avoiding one lazy SELECT per chunk.
    """
    pending = []
    seen_ids = set()
    for batch in results or ():
        for chunk, _score in batch or ():
            if not isinstance(chunk, TranscriptChunk) or chunk.id in seen_ids:
                continue
            state = sa_inspect(chunk, raiseerr=False)
            if state is not None and 'content' in state.unloaded:
                seen_ids.add(chunk.id)
                pending.append(chunk)
    if not pending:
        return
    contents = {
        chunk_id: content
        for chunk_id, content in db.session.query(
            TranscriptChunk.id, TranscriptChunk.content
        ).filter(TranscriptChunk.id.in_(seen_ids)).all()
    }
    for chunk in pending:
        if chunk.id in contents:
            set_committed_value(chunk, 'content', contents[chunk.id])


def semantic_search_chunks_many(user_id, queries, filters=None, top_k=5):
    """
    Perform semantic search on transcript chunks for several queries at once.
    Searches across user's own recordings and recordings shared with them.

    The queries are embedded in one request and scored against one filtered
    scan of the chunk table; each query still gets its own top_k, ranked
    exactly as a single semantic_search_chunks() call ranks it.

    Args:
        user_id (int): User ID for permission filtering
        queries (iterable[str]): Search queries
        filters (dict): Optional filters for tags, speakers, dates, recording_ids
        top_k (int): Number of top chunks to return per query

    Returns:
        list[SearchResults]: one (chunk, score) result per query, in the order
        given. The scores are cosine similarities, or keyword match ratios
        when search_mode is 'keyword' (the embeddings are unavailable; see
        search_mode_of()).
    """
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        # A negative index would widen the result to the whole library (#628)
        raise ValueError("top_k must be a positive integer")

    if isinstance(queries, (str, bytes, bytearray, dict)):
        raise ValueError("queries must be an iterable of strings")
    try:
        queries = list(queries)
    except TypeError:
        raise ValueError("queries must be an iterable of strings") from None
    if any(not isinstance(query, str) for query in queries):
        raise ValueError("each query must be a string")
    if not queries:
        return []

    def empty_results():
        return [SearchResults() for _ in queries]

    def keyword_fallback(reason):
        # The keyword path costs one LIKE scan per query, not an embedding.
        current_app.logger.warning(f"Semantic search degraded to keyword search: {reason}")
        return [SearchResults(basic_text_search_chunks(user_id, query, filters, top_k),
                              SEARCH_MODE_KEYWORD, reason) for query in queries]

    try:
        # If embeddings are not available, fall back to basic text search
        if not EMBEDDINGS_AVAILABLE:
            return keyword_fallback('embeddings_unavailable')

        if cosine_similarity is None:
            return keyword_fallback('cosine_similarity_unavailable')

        # Embed only the unique query texts not already in this run's cache.
        # Attribute the API call to the searching user so embedding cost
        # tracking shows who issued the query.
        cache = _QUERY_EMBEDDING_CACHE.get()
        if cache is None:
            cache = {}
        keys = [_embedding_cache_key(query) for query in queries]
        missing_queries = []
        missing_keys = []
        missing_seen = set()
        for key, query in zip(keys, queries):
            if key in cache or key in missing_seen:
                continue
            missing_seen.add(key)
            missing_queries.append(query)
            missing_keys.append(key)

        if missing_queries:
            if USE_API_EMBEDDINGS:
                new_vectors = _api_embed(missing_queries, user_id=user_id, input_type="query")
                if len(new_vectors) != len(missing_queries):
                    return keyword_fallback('embedding_api_unavailable')
            else:
                model = get_embedding_model()
                if not model:
                    return keyword_fallback('local_model_unavailable')
                new_vectors = model.encode(missing_queries)
                if len(new_vectors) != len(missing_queries):
                    raise ValueError("embedding model returned a wrong number of query vectors")
            for key, vector in zip(missing_keys, new_vectors):
                cache[key] = np.array(vector, dtype=np.float32, copy=True)

        query_vectors = [cache[key] for key in keys]

        chunks_query = _searchable_chunks_query(user_id, filters)
        if chunks_query is None:
            return empty_results()

        # Rank with content deferred: only the chunks that survive top-k need
        # their text loaded.
        chunks = (chunks_query
                  .options(defer(TranscriptChunk.content))
                  .filter(TranscriptChunk.embedding.isnot(None))
                  .all())
        if not chunks:
            return empty_results()

        expected_dim = int(query_vectors[0].shape[0])
        kept_chunks, embeddings_matrix = _chunk_vectors(chunks, expected_dim)
        if embeddings_matrix is None:
            return empty_results()

        # One sklearn call scores every query against the same matrix. It
        # replaces one call per query over an identical stack of vectors.
        query_matrix = np.asarray(query_vectors, dtype=np.float32)
        similarities = cosine_similarity(query_matrix, embeddings_matrix)

        results = []
        for row in similarities:
            order = _top_k_order(row, top_k)
            results.append(SearchResults([(kept_chunks[i], float(row[i])) for i in order]))
        _attach_recordings([pair for result in results for pair in result])
        return results

    except Exception as e:
        current_app.logger.error(f"Error in semantic search: {e}")
        return empty_results()


def semantic_search_chunks(user_id, query, filters=None, top_k=5):
    """
    Perform semantic search on transcript chunks with filtering.
    Searches across user's own recordings and recordings shared with them.

    Args:
        user_id (int): User ID for permission filtering
        query (str): Search query
        filters (dict): Optional filters for tags, speakers, dates, recording_ids
        top_k (int): Number of top chunks to return

    Returns:
        SearchResults: (chunk, score) pairs. The scores are cosine
        similarities, or keyword match ratios when search_mode is 'keyword'
        (the embeddings are unavailable; see search_mode_of()).
    """
    results = semantic_search_chunks_many(user_id, [query], filters, top_k)
    prefetch_chunk_content(results)
    return results[0]

# --- Helper Functions for Document Processing ---


def embeddings_are_local():
    """True when embeddings are computed on machines the administrator runs:
    the built-in local model, or an endpoint on a loopback or private address
    or a .local/.lan/.internal host. Used to show "local" in place of $0."""
    if not USE_API_EMBEDDINGS:
        return True
    import ipaddress
    from urllib.parse import urlparse
    host = (urlparse(EMBEDDING_BASE_URL).hostname or '').lower()
    if host in ('localhost',) or host.endswith(('.local', '.lan', '.internal', '.localhost')):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        return False


# Hot-applied System Settings (high priority) with environment fallback.
from src.utils.system_settings import module_attributes
_self, __getattr__ = module_attributes(__name__, 'ENABLE_INTERNAL_SHARING')
