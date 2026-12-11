#!/usr/bin/env python3
"""
Test script for Inquire Mode functionality.

These tests create their own isolated data inside the app context rather than
relying on rows already present in the database, so they run correctly against
the fresh, empty DB that conftest.py provisions for the pytest suite.
"""
import os
import sys
import uuid

# Add the parent directory to the path to import app
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db, User, Recording, TranscriptChunk, InquireSession


def _unique_suffix():
    """Return a short unique token so test rows never collide on unique cols."""
    return uuid.uuid4().hex[:8]


def test_database_models():
    """Create a user, recording, chunk and inquire session and assert they persist."""
    with app.app_context():
        # The schema must contain the inquire-mode tables.
        from sqlalchemy import inspect
        inspector = inspect(db.engine)
        tables = inspector.get_table_names()
        assert 'transcript_chunk' in tables, "transcript_chunk table missing from schema"
        assert 'inquire_session' in tables, "inquire_session table missing from schema"

        suffix = _unique_suffix()
        user = User(username=f"inq_{suffix}", email=f"inq_{suffix}@example.com")
        db.session.add(user)
        db.session.commit()

        recording = Recording(
            user_id=user.id,
            title=f"Test Recording {suffix}",
            status="COMPLETED",
        )
        db.session.add(recording)
        db.session.commit()

        chunk = TranscriptChunk(
            recording_id=recording.id,
            user_id=user.id,
            chunk_index=0,
            content="This is a test transcription chunk.",
            start_time=0.0,
            end_time=5.0,
            speaker_name="Test Speaker",
        )
        db.session.add(chunk)

        session = InquireSession(
            user_id=user.id,
            session_name="Test Session",
            filter_tags='[]',
            filter_speakers='["Test Speaker"]',
        )
        db.session.add(session)
        db.session.commit()

        try:
            # The rows must be retrievable and carry the data we stored.
            stored_chunk = db.session.get(TranscriptChunk, chunk.id)
            assert stored_chunk is not None
            assert stored_chunk.recording_id == recording.id
            assert stored_chunk.user_id == user.id
            assert stored_chunk.content == "This is a test transcription chunk."
            assert stored_chunk.speaker_name == "Test Speaker"

            stored_session = db.session.get(InquireSession, session.id)
            assert stored_session is not None
            assert stored_session.user_id == user.id
            assert stored_session.session_name == "Test Session"
            assert stored_session.filter_speakers == '["Test Speaker"]'
        finally:
            # Clean up so repeat runs / other tests start from a clean slate.
            db.session.delete(chunk)
            db.session.delete(session)
            db.session.delete(recording)
            db.session.delete(user)
            db.session.commit()


def test_chunking_functions():
    """Exercise the real chunking/embedding helpers re-exported by src.app."""
    with app.app_context():
        from src.app import (
            chunk_transcription,
            generate_embeddings,
            serialize_embedding,
            deserialize_embedding,
        )

        # chunk_transcription must split a long passage into ordered chunks.
        test_text = (
            "This is a test sentence. This is another sentence for testing. "
            "And here's a third sentence to make sure chunking works properly "
            "with longer text that should be split into multiple chunks."
        )
        chunks = chunk_transcription(test_text, max_chunk_length=100, overlap=20)
        assert isinstance(chunks, list)
        assert len(chunks) >= 1
        # Every chunk must be a non-empty string.
        assert all(isinstance(c, str) and c.strip() for c in chunks)
        # With max_chunk_length=100 on this ~190-char passage we expect a split.
        assert len(chunks) > 1, f"expected multiple chunks, got {len(chunks)}"

        # generate_embeddings' documented contract: one vector per input when an
        # embedding backend is available (API mode via EMBEDDING_BASE_URL, or a
        # local sentence-transformers model), otherwise an EMPTY list — it does
        # not return None placeholders. sentence-transformers isn't a hard
        # dependency (it's absent in CI), so assert whichever applies here.
        from src.services.embeddings import USE_API_EMBEDDINGS, LOCAL_EMBEDDINGS_AVAILABLE
        # The backend itself is stubbed: this test checks the helper's
        # contract, not a live service or a model download. A busy endpoint
        # made the API path flaky (#412 F2); the local path loaded the real
        # sentence-transformers model whenever an earlier test had reloaded
        # the module without EMBEDDING_BASE_URL, and that load can fail.
        from contextlib import nullcontext
        from unittest.mock import patch as _patch
        import numpy as _np

        class _FakeModel:
            def encode(self, texts):
                return _np.ones((len(texts), 8), dtype=_np.float32)

        if USE_API_EMBEDDINGS:
            stub = _patch("src.services.embeddings._api_embed",
                          side_effect=lambda texts, user_id=None: [_np.ones(8, dtype=_np.float32) for _ in texts])
        elif LOCAL_EMBEDDINGS_AVAILABLE:
            stub = _patch("src.services.embeddings.get_embedding_model", return_value=_FakeModel())
        else:
            stub = nullcontext()
        with stub:
            embeddings = generate_embeddings(["test sentence", "another test"])
        assert isinstance(embeddings, list)
        if USE_API_EMBEDDINGS or LOCAL_EMBEDDINGS_AVAILABLE:
            assert len(embeddings) == 2, "one embedding per input when a backend is available"
            # The vectors must survive a serialize/deserialize round-trip.
            restored = deserialize_embedding(serialize_embedding(embeddings[0]))
            assert restored is not None
        else:
            assert embeddings == [], "no embedding backend -> documented empty-list contract"


def test_a_transcript_edit_reindexes_inquire_chunks():
    """Editing a transcript must rebuild the Inquire chunks, or semantic search
    keeps answering from the old text. Speaker renames are checked in
    test_speaker_assignment.py::test_rename_reindexes_and_rewrites_the_export."""
    import json
    from unittest.mock import patch
    app.config['WTF_CSRF_ENABLED'] = False
    segment = {"speaker": "SPEAKER_00", "sentence": "Hello.", "start_time": 0.0, "end_time": 1.0}
    with app.app_context():
        suffix = _unique_suffix()
        user = User(username=f"inq_{suffix}", email=f"inq_{suffix}@example.com")
        db.session.add(user)
        db.session.commit()
        recording = Recording(user_id=user.id, title="Edited", status="COMPLETED",
                              transcription=json.dumps([segment]))
        db.session.add(recording)
        db.session.commit()
        user_id, recording_id = user.id, recording.id
    try:
        client = app.test_client()
        with client.session_transaction() as session:
            session['_user_id'] = str(user_id)
            session['_fresh'] = True
        with patch('src.api.recordings.reindex_recording_chunks_async') as reindex, \
             patch('src.api.recordings.export_recording'):
            resp = client.post(f'/recording/{recording_id}/update_transcript',
                               json={'transcript_data': [dict(segment, sentence='Edited.')]})
        assert resp.status_code == 200, resp.get_data(as_text=True)[:300]
        reindex.assert_called_once_with(recording_id)
    finally:
        with app.app_context():
            Recording.query.filter_by(id=recording_id).delete()
            User.query.filter_by(id=user_id).delete()
            db.session.commit()


def test_reindex_is_noop_when_inquire_disabled():
    """With Inquire mode off no index job is queued for a recording, so an
    install without an embedding backend spawns no work. With it on, the job
    of the recording's owner is queued."""
    from unittest.mock import patch
    from src.api import recordings as rec

    with app.app_context():
        suffix = _unique_suffix()
        user = User(username=f"inq_{suffix}", email=f"inq_{suffix}@example.com")
        db.session.add(user)
        db.session.commit()
        recording = Recording(user_id=user.id, title="Indexed", status="COMPLETED")
        db.session.add(recording)
        db.session.commit()
        user_id, recording_id = user.id, recording.id
        try:
            with patch.object(rec.job_queue, 'enqueue') as enqueue:
                with patch.object(rec, 'ENABLE_INQUIRE_MODE', True):
                    rec.reindex_recording_chunks_async(recording_id)
                enqueue.assert_called_once_with(user_id, recording_id, 'index_chunks')
                enqueue.reset_mock()
                with patch.object(rec, 'ENABLE_INQUIRE_MODE', False):
                    rec.reindex_recording_chunks_async(recording_id)
                enqueue.assert_not_called()
        finally:
            Recording.query.filter_by(id=recording_id).delete()
            User.query.filter_by(id=user_id).delete()
            db.session.commit()


def main():
    """Run all tests (standalone, without pytest)."""
    print("Starting Inquire Mode Tests...\n")

    tests = [
        ("Database Models", test_database_models),
        ("Chunking Functions", test_chunking_functions),
        ("Edits Reindex Chunks", test_speaker_and_transcript_edits_reindex_inquire_chunks),
        ("Reindex No-op When Disabled", test_reindex_is_noop_when_inquire_disabled),
    ]

    all_passed = True
    for test_name, test_func in tests:
        print(f"--- {test_name} ---")
        try:
            test_func()
            print(f"PASS - {test_name}")
        except Exception as e:
            print(f"FAIL - {test_name}: {e}")
            all_passed = False

    print("\nAll tests passed!" if all_passed else "\nSome tests failed.")
    return all_passed


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
