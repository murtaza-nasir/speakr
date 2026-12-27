"""Helpers and fixtures for the agentic inquire tests.

Moved verbatim out of tests/test_inquire_agent.py so importing tests no
longer depend on that test module.
"""
import json
import os
import sys
import uuid

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import Recording, RecordingTag, Tag, User
class NS:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def text_chunk(s):
    return NS(choices=[NS(delta=NS(content=s, tool_calls=None))])


def tool_chunk(idx, call_id=None, name=None, args=None):
    fn = NS(name=name, arguments=args)
    return NS(choices=[NS(delta=NS(content=None, tool_calls=[NS(index=idx, id=call_id, function=fn)]))])


def nonstream_response(text):
    return NS(choices=[NS(message=NS(content=text))])


class FakeLLM:
    """Scripted stand-in for call_chat_completion.

    Each entry in `script` is either a list of stream chunks (returned as an
    iterator when stream=True), a nonstream response object, or an Exception
    to raise.
    """

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def __call__(self, messages=None, tools=None, tool_choice=None, temperature=None,
                 stream=False, max_tokens=None, user_id=None, operation_type=None,
                 response_format=None):
        self.calls.append({'messages': messages, 'tools': tools, 'stream': stream,
                           'operation_type': operation_type})
        if not self.script:
            raise AssertionError('FakeLLM script exhausted')
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, list):
            return iter(item)
        return item


def parse_events(events):
    """The events of a stream: dicts pass through, SSE strings are parsed."""
    out = []
    for event in events:
        if isinstance(event, dict):
            out.append(event)
            continue
        assert event.startswith('data: ')
        out.append(json.loads(event[len('data: '):].strip()))
    return out


USER_CTX = {'name': 'Testy', 'title': 'analyst', 'company': 'ACME', 'output_language': None}


SEGMENTS = [{'speaker': f'S{i % 2}', 'sentence': f'sentence number {i}',
             'start_time': i * 2.0, 'end_time': i * 2.0 + 1.5}
            for i in range(300)]


@pytest.fixture
def env_agent():
    saved = {}
    keys = ['ENABLE_INQUIRE_AGENT', 'INQUIRE_AGENT_MAX_STEPS', 'INQUIRE_AGENT_TOOL_MODE',
            'INQUIRE_AGENT_TOOL_RESULT_TOKENS', 'INQUIRE_AGENT_TIMEOUT_SECONDS',
            'INQUIRE_CONTEXT_BUDGET_TOKENS', 'INQUIRE_DEFAULT_ALLOW_SUMMARIES',
            'INQUIRE_DEFAULT_ALLOW_NOTES']
    for k in keys:
        saved[k] = os.environ.pop(k, None)
    yield
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@pytest.fixture
def data(env_agent):
    """Two users; owner has three recordings (one tagged, one older, one from
    the other user injected only for ownership tests)."""
    with app.app_context():
        suffix = uuid.uuid4().hex[:8]
        owner = User(username=f'agent_o_{suffix}', email=f'ao_{suffix}@example.com', password='x')
        other = User(username=f'agent_x_{suffix}', email=f'ax_{suffix}@example.com', password='x')
        db.session.add_all([owner, other])
        db.session.flush()

        tag = Tag(name=f'agtag_{suffix}', user_id=owner.id)
        db.session.add(tag)
        db.session.flush()

        from datetime import datetime
        r1 = Recording(user_id=owner.id, title='Weekly Sync', status='COMPLETED',
                       transcription=json.dumps(SEGMENTS), summary='sum of weekly sync',
                       notes='owner notes r1', participants='Alice, Bob',
                       meeting_date=datetime(2026, 8, 20, 10, 0))
        r2 = Recording(user_id=owner.id, title='Old Planning', status='COMPLETED',
                       transcription='plain text transcript ' * 50,
                       meeting_date=datetime(2026, 1, 5, 9, 0))
        r3 = Recording(user_id=other.id, title='Foreign Rec', status='COMPLETED',
                       transcription=json.dumps(SEGMENTS[:5]), notes='not yours',
                       meeting_date=datetime(2026, 8, 21, 9, 0))
        db.session.add_all([r1, r2, r3])
        db.session.flush()
        db.session.add(RecordingTag(recording_id=r1.id, tag_id=tag.id))
        db.session.commit()

        ids = {'owner': owner.id, 'other': other.id, 'tag': tag.id,
               'r1': r1.id, 'r2': r2.id, 'r3': r3.id}
        yield ids

        RecordingTag.query.filter_by(recording_id=ids['r1']).delete()
        Recording.query.filter(Recording.id.in_([ids['r1'], ids['r2'], ids['r3']])).delete(synchronize_session=False)
        Tag.query.filter_by(id=ids['tag']).delete()
        User.query.filter(User.id.in_([ids['owner'], ids['other']])).delete(synchronize_session=False)
        db.session.commit()
