"""Which requests read the long text columns of the recordings.

A transcript can hold hundreds of kilobytes. The Inquire filters and the
bulk actions do not need it, and a text search has to scan it, but once. The
statements of each request are collected, and the answers are checked beside
them. ?fields=name of GET /speakers leaves the voice samples unread.

SHARED-DB: everything is created under a fresh user and removed afterwards.
"""

import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import event

from src.app import app, db
from src.models import Recording, RecordingTag, Speaker, Tag, User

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
        RecordingTag.query.filter(RecordingTag.recording_id.in_(ids)).delete(synchronize_session=False)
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
