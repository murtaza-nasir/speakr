"""Fixtures and helpers for the inquire HTTP tests.

Moved verbatim out of tests/test_cov_inquire.py so importing tests no longer
depend on that test module. The app.config line mirrors the source module:
tests that imported the helpers from there got CSRF disabled at import time.
"""
import contextlib
import json
import os
import sys
import uuid
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import Recording, TranscriptChunk, User

app.config['WTF_CSRF_ENABLED'] = False
def _suffix():
    return uuid.uuid4().hex[:8]


def _drain_app_contexts():
    """Pop any Flask app contexts that leaked onto the stack.

    The inquire chat endpoint streams from a generator that does
    `ctx = app.app_context(); ctx.push()` and only pops it in a `finally`. When
    a test reads the SSE Response without exhausting/closing the generator, that
    `finally` never runs and the pushed context lingers — corrupting db.session
    for *later* tests (stale identity-map hits, wrong-owner lookups). We pop them
    defensively so every test starts with a clean context stack and session.
    """
    from flask import has_app_context
    popped = 0
    while has_app_context() and popped < 50:
        try:
            # Pop whatever is currently on top of the stack.
            from flask.globals import app_ctx as _current  # type: ignore
            _current._get_current_object().pop()
        except Exception:
            break
        popped += 1


@pytest.fixture
def client():
    _drain_app_contexts()
    with app.app_context():
        db.session.remove()
    yield app.test_client()
    _drain_app_contexts()
    with app.app_context():
        db.session.remove()


@contextlib.contextmanager
def _login(client, user_id):
    with client.session_transaction() as s:
        s['_user_id'] = str(user_id)
        s['_fresh'] = True
    yield


def _make_user(**overrides):
    """Create and persist a user; returns the (detached-safe) id + a fresh getter."""
    suffix = _suffix()
    with app.app_context():
        user = User(
            username=overrides.get('username', f"inqcov_{suffix}"),
            email=overrides.get('email', f"inqcov_{suffix}@example.com"),
            name=overrides.get('name', "Test User"),
            job_title=overrides.get('job_title'),
            company=overrides.get('company'),
            output_language=overrides.get('output_language'),
        )
        db.session.add(user)
        db.session.commit()
        return user.id


def _make_recording(user_id, **overrides):
    with app.app_context():
        rec = Recording(
            user_id=user_id,
            title=overrides.get('title', f"Rec {_suffix()}"),
            status=overrides.get('status', 'COMPLETED'),
            transcription=overrides.get('transcription', "Full transcript text here."),
            participants=overrides.get('participants'),
            meeting_date=overrides.get('meeting_date'),
        )
        db.session.add(rec)
        db.session.commit()
        return rec.id


def _make_chunk(user_id, recording_id, **overrides):
    with app.app_context():
        chunk = TranscriptChunk(
            recording_id=recording_id,
            user_id=user_id,
            chunk_index=overrides.get('chunk_index', 0),
            content=overrides.get('content', "A relevant chunk of conversation."),
            start_time=overrides.get('start_time', 0.0),
            end_time=overrides.get('end_time', 5.0),
            speaker_name=overrides.get('speaker_name'),
        )
        db.session.add(chunk)
        db.session.commit()
        return chunk.id


def _get_chunk_pair(chunk_id, similarity=0.9):
    """Return a real, session-attached (chunk, similarity) tuple usable inside an
    app context, mirroring what semantic_search_chunks yields.

    Must be called from within an active app context. We eager-load the parent
    Recording (joinedload) so chunk.recording stays accessible even after the
    chat generator's nested app-context exits and detaches the chunk — mirroring
    real semantic_search_chunks results, which the caller consumes lazily.
    """
    from sqlalchemy.orm import joinedload
    chunk = (db.session.query(TranscriptChunk)
             .options(joinedload(TranscriptChunk.recording))
             .filter_by(id=chunk_id)
             .first())
    return (chunk, similarity)


def _sse_events(resp):
    """Parse an SSE Response into a list of decoded JSON payload dicts."""
    body = resp.get_data(as_text=True)
    # Close the streaming response so the generator's finally (ctx.pop()) runs and
    # no app context leaks into the next test.
    try:
        resp.close()
    except Exception:
        pass
    events = []
    for line in body.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            payload = line[len("data:"):].strip()
            try:
                events.append(json.loads(payload))
            except json.JSONDecodeError:
                pass
    return events


def _llm_msg(content):
    """Build a fake OpenAI-style completion response object."""
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message.content = content
    return resp


def _by_operation(router, answer):
    """call_chat_completion serves the router and the enrichment step as well
    as the answer, all on the chat model (#661): each call goes to `router`
    or `answer` by its operation type."""
    def call(*args, **kwargs):
        if kwargs.get('operation_type') in ('query_routing', 'query_enrichment'):
            return router(*args, **kwargs)
        return answer(*args, **kwargs)
    return call


def _stream_chunks(texts):
    """Build a fake streaming iterator yielding delta chunks of `texts`."""
    out = []
    for t in texts:
        ch = MagicMock()
        ch.choices = [MagicMock()]
        ch.choices[0].delta.content = t
        ch.choices[0].finish_reason = None
        out.append(ch)
    return iter(out)


def _rag_router_then(enrichment_json):
    """call_chat_completion side_effect: route to RAG, then return the given JSON
    string as the query-enrichment response."""
    def _se(messages, **kwargs):
        if kwargs.get('operation_type') == 'query_routing':
            return _llm_msg("RAG")
        return _llm_msg(enrichment_json)
    return _se


def _capturing_chat_completion(captured, texts=("answer",)):
    """call_chat_completion side_effect that records the system prompt + kwargs of
    the (first) answer call, then streams `texts` back."""
    def _se(messages, **kwargs):
        if 'system_prompt' not in captured:
            captured['system_prompt'] = messages[0]['content']
            captured['kwargs'] = kwargs
        return _stream_chunks(list(texts))
    return _se
