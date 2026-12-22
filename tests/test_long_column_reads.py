"""Which requests read the long text columns of the recordings.

A transcript can hold hundreds of kilobytes. The Inquire filters and the
bulk actions, the semantic search and the retention run do not need it, and a
text search has to scan it, but once. The statements of each request are
collected, and the answers are checked beside them. ?fields=name of GET /speakers leaves the voice samples unread.

SHARED-DB: everything is created under a fresh user and removed afterwards.
"""

import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from sqlalchemy import event

from src.app import app, db
from src.models import Recording, RecordingTag, Speaker, Tag, TranscriptChunk, User
from src.services import embeddings, retention

app.config['WTF_CSRF_ENABLED'] = False

START = datetime(2026, 3, 1, 12, 0)


@contextmanager
def collected():
    """{'sql': statements of this thread, 'commits': their number}"""
    seen = {'sql': [], 'commits': 0}
    thread = threading.get_ident()

    def statement(conn, cursor, sql, parameters, context, executemany):
        if threading.get_ident() == thread:
            seen['sql'].append(sql)

    def commit(conn):
        if threading.get_ident() == thread:
            seen['commits'] += 1

    with app.app_context():
        engine = db.engine
    event.listen(engine, 'before_cursor_execute', statement)
    event.listen(engine, 'commit', commit)
    try:
        yield seen
    finally:
        event.remove(engine, 'before_cursor_execute', statement)
        event.remove(engine, 'commit', commit)


@pytest.fixture
def library():
    """Seven recordings, five with the word "budget"; two tags on the first."""
    s = uuid.uuid4().hex[:8]
    with app.app_context():
        user = User(username=f'long_{s}', email=f'long_{s}@local.test', password='x')
        db.session.add(user)
        db.session.flush()
        ids = []
        for n in range(7):
            r = Recording(user_id=user.id, title=f'R{n}', status='COMPLETED', is_inbox=True, participants=f'Ana, P{n}',
                          transcription='the budget' if n < 5 else 'nothing', created_at=START + timedelta(hours=n))
            db.session.add(r)
            db.session.flush()
            ids.append(r.id)
        tags = [Tag(name=f'{name}{s}', user_id=user.id) for name in ('one', 'two')]
        db.session.add_all([*tags, Speaker(name='Ana', user_id=user.id, use_count=3),
                            Speaker(name='Ben', user_id=user.id, use_count=5),
                            Speaker(name='SPEAKER_00', user_id=user.id, use_count=9)])
        db.session.flush()
        db.session.add_all([RecordingTag(recording_id=ids[0], tag_id=t.id) for t in tags])
        db.session.commit()
        world = {'user': user.id, 'ids': ids, 'tags': [t.name for t in tags]}
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['_user_id'] = str(world['user'])
        sess['_fresh'] = True
    world['client'] = client
    yield world
    with app.app_context():
        for model in (RecordingTag, TranscriptChunk):
            model.query.filter(model.recording_id.in_(ids)).delete(synchronize_session=False)
        for model in (Recording, Tag, Speaker):
            model.query.filter_by(user_id=world['user']).delete()
        db.session.delete(db.session.get(User, world['user']))
        db.session.commit()


def reads_transcripts(sql):
    return 'recording.transcription ' in sql or 'recording.transcription,' in sql


def test_available_filters_read_no_transcript(library):
    with patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), collected() as seen:
        data = library['client'].get('/api/inquire/available_filters').get_json()
    assert data['speakers'] == ['Ana', *(f'P{n}' for n in range(7))]
    assert [r['id'] for r in data['recordings']] == library['ids'][::-1]
    assert data['recordings'][0] == {'id': library['ids'][-1], 'title': 'R6', 'meeting_date': None}
    assert sorted(t['recording_count'] for t in data['tags']) == [1, 1]
    assert not [sql for sql in seen['sql'] if reads_transcripts(sql)]


@pytest.mark.parametrize('sort_by', ['created_at', 'meeting_date'])
def test_a_text_search_scans_the_transcripts_once(library, sort_by):
    found = library['ids'][4::-1]
    for page, rows in ((1, found[:2]), (2, found[2:4]), (3, found[4:]), (4, [])):
        with collected() as seen:
            data = library['client'].get('/api/recordings', query_string={
                'q': 'BUDGET', 'per_page': 2, 'page': page, 'sort_by': sort_by}).get_json()
        assert [r['id'] for r in data['recordings']] == rows
        assert data['pagination']['total'] == 5
        assert data['pagination']['total_pages'] == 3
        assert data['pagination']['has_next'] == (page < 3)
        assert len([sql for sql in seen['sql'] if 'LIKE' in sql.upper() and 'recording.transcription' in sql]) == 1


def test_a_text_search_with_two_tags_keeps_a_row_per_tag(library):
    query = ' '.join(f'tag:{name}' for name in library['tags'])
    for q in (query, f'{query} budget'):
        data = library['client'].get('/api/recordings', query_string={'q': q}).get_json()
        assert [r['id'] for r in data['recordings']] == [library['ids'][0]] * 2
        assert data['pagination']['total'] == 2


@pytest.mark.parametrize('field,column,value', [('inbox', 'is_inbox', False), ('highlight', 'is_highlighted', True),
                                                ('archive', 'is_archived', True)])
def test_bulk_toggle_commits_once_and_reads_no_transcript(library, field, column, value):
    with collected() as seen:
        data = library['client'].post('/api/recordings/bulk-toggle', json={
            'recording_ids': library['ids'], 'field': field, 'value': value}).get_json()
    assert data['affected_ids'] == library['ids']
    assert seen['commits'] <= 1
    assert not [sql for sql in seen['sql'] if reads_transcripts(sql)]
    with app.app_context():
        rows = Recording.query.filter(Recording.id.in_(library['ids'])).all()
        assert {getattr(r, column) for r in rows} == {value}


def test_the_short_form_of_the_speakers(library):
    with collected() as seen:
        short = library['client'].get('/speakers?fields=name').get_json()
    full = library['client'].get('/speakers').get_json()
    assert [s['name'] for s in short] == ['Ben', 'Ana']
    assert short == [{'id': s['id'], 'name': s['name']} for s in full]
    assert not [sql for sql in seen['sql'] if 'speaker_voice_sample' in sql]


def test_cosine_similarity():
    a = np.array([[1, 0], [0, 0]], dtype=np.float32)
    b = np.array([[2, 0], [0, 3], [1, 1], [0, 0], [-1, 0]], dtype=np.float32)
    scores = embeddings.cosine_similarity(a, b)
    assert scores.dtype == np.float32
    assert scores[0] == pytest.approx([1, 0, 0.5 ** 0.5, 0, -1])
    assert scores[1] == pytest.approx([0] * 5)


def test_semantic_search_ranks_without_the_long_text(library):
    ids, model = library['ids'], MagicMock()
    model.encode.side_effect = lambda texts: np.array([[1, 0]] * len(texts), dtype=np.float32)
    with app.app_context():
        for n, vector in enumerate(([0, 1], [1, 0], [1, 1], [0, 0])):
            db.session.add(TranscriptChunk(recording_id=ids[n], user_id=library['user'], chunk_index=0, content=f'chunk {n}',
                                           embedding=np.array(vector, dtype=np.float32).tobytes()))
        db.session.commit()
    with app.app_context(), patch.object(embeddings, 'EMBEDDINGS_AVAILABLE', True), \
            patch.object(embeddings, 'USE_API_EMBEDDINGS', False), \
            patch.object(embeddings, 'get_embedding_model', return_value=model), collected() as seen:
        found = [(chunk.content, chunk.recording.title, round(score, 3))
                 for chunk, score in embeddings.semantic_search_chunks(library['user'], 'q', top_k=2)]
    assert found == [('chunk 1', 'R1', 1.0), ('chunk 2', 'R2', 0.707)]
    assert not [sql for sql in seen['sql'] if reads_transcripts(sql)]
    ranking = [sql for sql in seen['sql'] if 'transcript_chunk.embedding IS NOT NULL' in sql]
    assert len(ranking) == 1 and 'speaker_name' not in ranking[0]


def test_retention_reads_no_transcript(library):
    with app.app_context(), patch.object(retention, 'ENABLE_AUTO_DELETION', True, create=True), \
            patch.object(retention, 'GLOBAL_RETENTION_DAYS', 0, create=True), collected() as seen:
        stats = retention.process_auto_deletion()
        query = Recording.query.filter(Recording.id.in_(library['ids']))
        batches = [r.id for r in retention._in_batches(query, library['ids'], size=3)]
    assert stats['checked'] >= 7 and not stats['errors']
    assert sorted(batches) == library['ids']
    assert not [sql for sql in seen['sql'][:-3] if reads_transcripts(sql)]
