"""Transcript text stays inside its own subtitle cue (#750).

A segment whose text holds blank lines, a cue number and a timing line used
to come out of the SRT and VTT export, and of subtitle templates, as more than
one cue. Each segment now gives exactly one cue: blank lines are dropped and
timing arrows in the text are written so that no reader parses them.

SHARED-DB: the user, token and recording are removed afterwards.
"""

import json
import os
import re
import secrets
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db  # noqa: E402
from src.models import APIToken, Recording, User  # noqa: E402
from src.utils.token_auth import hash_token  # noqa: E402
from src.utils.transcript_render import render_segments, subtitle_cue_text  # noqa: E402

SRT_INJECTION = "SAFE\n\n2\n00:00:01,000 --> 00:00:02,000\nINJECTED_CUE_MARKER"
VTT_INJECTION = "SAFE\r\n\r\n2\n00:00:01.000 --> 00:00:02.000\nWEBVTT\nNOTE INJECTED_CUE_MARKER"
SRT_TEMPLATE = "{{index}}\n{{start_time|srt}} --> {{end_time|srt}}\n{{text}}\n"
VTT_TEMPLATE = "{{start_time|vtt}} --> {{end_time|vtt}}\n<v {{speaker}}>{{text}}\n"
TIMING = re.compile(r'^\S+ --> \S+$', re.MULTILINE)


def _cues(content):
    """Blocks separated by blank lines, without the WEBVTT header block."""
    blocks = [b for b in re.split(r'\n\s*\n', content.strip()) if b.strip()]
    return [b for b in blocks if b.strip() != 'WEBVTT']


@pytest.mark.parametrize('kind, arrow', [('srt', '->'), ('vtt', '--&gt;')])
def test_the_cue_text(kind, arrow):
    assert subtitle_cue_text('Hello there.', kind) == 'Hello there.'
    assert subtitle_cue_text('line one\nline two', kind) == 'line one\nline two'
    assert subtitle_cue_text(' a\r\n\r\n  \nb\rc', kind) == ' a\nb\nc'
    assert subtitle_cue_text('x --> y', kind) == f'x {arrow} y'
    assert subtitle_cue_text(None, kind) == ''


@pytest.mark.parametrize('template, header, text', [
    (SRT_TEMPLATE, None, SRT_INJECTION),
    (VTT_TEMPLATE, 'WEBVTT', VTT_INJECTION),
])
def test_a_subtitle_template_writes_one_cue_per_segment(template, header, text):
    segments = [{'speaker': 'Alice', 'sentence': text, 'start_time': 0, 'end_time': 1},
                {'speaker': 'Bob\n\n9', 'sentence': 'Next.', 'start_time': 1, 'end_time': 2}]
    content = render_segments(segments, template, header)
    assert len(_cues(content)) == 2
    assert len(TIMING.findall(content)) == 2
    assert content.count('INJECTED_CUE_MARKER') == 1
    assert 'Next.' in _cues(content)[1]


def test_a_plain_template_is_unchanged():
    segments = [{'speaker': 'Alice', 'sentence': 'a --> b\n\nc', 'start_time': 0, 'end_time': 1}]
    assert render_segments(segments, '[{{speaker}}]: {{text}}') == '[Alice]: a --> b\n\nc'


@pytest.fixture
def world():
    with app.app_context():
        s = secrets.token_hex(4)
        user = User(username=f'cue_{s}', email=f'cue_{s}@local.test', password='x')
        db.session.add(user)
        db.session.commit()
        token = f'tok-{secrets.token_urlsafe(16)}'
        db.session.add(APIToken(user_id=user.id, token_hash=hash_token(token), name='cue'))
        recs = {}
        for name, text in (('srt', SRT_INJECTION), ('vtt', VTT_INJECTION)):
            rec = Recording(user_id=user.id, title='Cue', status='COMPLETED', original_filename='a.wav',
                            transcription=json.dumps([
                                {'speaker': 'Alice', 'sentence': text, 'start_time': 0, 'end_time': 1},
                                {'speaker': 'Bob', 'sentence': 'Plain line.', 'start_time': 1, 'end_time': 2}]))
            db.session.add(rec)
            db.session.flush()
            recs[name] = rec.id
        db.session.commit()
        ids = {'user': user.id, 'token': token, **recs}
    yield ids
    with app.app_context():
        db.session.rollback()
        Recording.query.filter_by(user_id=ids['user']).delete()
        APIToken.query.filter_by(user_id=ids['user']).delete()
        User.query.filter_by(id=ids['user']).delete()
        db.session.commit()


@pytest.mark.parametrize('fmt', ['srt', 'vtt'])
def test_the_api_export_writes_one_cue_per_segment(world, fmt):
    with app.test_client() as c:
        resp = c.get(f'/api/v1/recordings/{world[fmt]}/transcript?format={fmt}',
                     headers={'Authorization': f"Bearer {world['token']}"})
    assert resp.status_code == 200
    content = resp.get_json()['content']
    cues = _cues(content)
    assert len(cues) == 2
    assert len(TIMING.findall(content)) == 2
    assert content.count('INJECTED_CUE_MARKER') == 1
    assert cues[1].endswith('<v Bob>Plain line.')
    if fmt == 'srt':
        assert [c.split('\n')[0] for c in cues] == ['1', '2']
    else:
        assert content.count('WEBVTT') == 2 and content.startswith('WEBVTT\n\n')
