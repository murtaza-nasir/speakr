"""Who may reprocess a recording, and when, through every route that does it.

The rule lives in src/services/reprocessing.py (reprocess_error,
batch_size_error): edit access to the recording is required, a recording that
is processing or waiting to be processed is refused, and a bulk or batch
request names at most MAX_BATCH_REPROCESS recordings. Each case below runs
through every reprocess route, so a route that drifts from the rule fails
here. The routes keep their own codes for a refusal and a missing recording.

SHARED-DB: users, tokens, shares and recordings are removed afterwards.
"""

import os
import pathlib
import secrets
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import APIToken, Event, InternalShare, Recording, User
from src.services.job_queue import job_queue
from src.utils.token_auth import hash_token

TRANSCRIPT = "Speaker 1: We agreed to move the launch to next quarter."

# channel: (method path, body, kind of job)
CHANNELS = {
    'web_transcription': ('/recording/{id}/reprocess_transcription', None, 'reprocess_transcription'),
    'web_summary': ('/recording/{id}/reprocess_summary', None, 'reprocess_summary'),
    'web_generate_summary': ('/recording/{id}/generate_summary', None, 'summarize'),
    'web_bulk_transcription': ('/api/recordings/bulk-reprocess', {'type': 'transcription'}, 'reprocess_transcription'),
    'web_bulk_summary': ('/api/recordings/bulk-reprocess', {'type': 'summary'}, 'reprocess_summary'),
    'v1_transcribe': ('/api/v1/recordings/{id}/transcribe', None, 'reprocess_transcription'),
    'v1_summarize': ('/api/v1/recordings/{id}/summarize', None, 'reprocess_summary'),
    'v1_batch_transcribe': ('/api/v1/recordings/batch/transcribe', {}, 'reprocess_transcription'),
}
BULK = ('web_bulk_transcription', 'web_bulk_summary')
BATCH = ('v1_batch_transcribe',)


@pytest.fixture
def people():
    with app.app_context():
        s = secrets.token_hex(4)
        owner = User(username=f"rr_o_{s}", email=f"rr_o_{s}@local.test", password="x")
        peer = User(username=f"rr_p_{s}", email=f"rr_p_{s}@local.test", password="x")
        db.session.add_all([owner, peer])
        db.session.commit()
        tokens = {}
        for who in (owner, peer):
            plain = f"tok-{secrets.token_urlsafe(16)}"
            db.session.add(APIToken(user_id=who.id, token_hash=hash_token(plain), name="reprocess-rule"))
            tokens[who.id] = plain
        db.session.commit()
        ids = {'owner': owner.id, 'peer': peer.id, 'tokens': tokens}
    with patch("src.app.ENABLE_INTERNAL_SHARING", True):
        yield ids
    with app.app_context():
        users = [ids['owner'], ids['peer']]
        recs = [r.id for r in Recording.query.filter(Recording.user_id.in_(users)).all()]
        Event.query.filter(Event.recording_id.in_(recs)).delete(synchronize_session=False)
        InternalShare.query.filter(InternalShare.recording_id.in_(recs)).delete(synchronize_session=False)
        Recording.query.filter(Recording.id.in_(recs)).delete(synchronize_session=False)
        APIToken.query.filter(APIToken.user_id.in_(users)).delete(synchronize_session=False)
        User.query.filter(User.id.in_(users)).delete(synchronize_session=False)
        db.session.commit()


def _recording(owner_id, status='COMPLETED', share_with=None, can_edit=False):
    with app.app_context():
        rec = Recording(user_id=owner_id, title="Reprocess rule", status=status, original_filename="a.wav",
                        audio_path="local://a.wav", transcription=TRANSCRIPT, summary="Old summary")
        db.session.add(rec)
        db.session.commit()
        if share_with:
            db.session.add(InternalShare(recording_id=rec.id, owner_id=owner_id,
                                         shared_with_user_id=share_with, can_edit=can_edit))
            db.session.commit()
        return rec.id


def _request(people, who, channel, ids):
    """(status, code, job types queued) of one request through one route."""
    path, body, _kind = CHANNELS[channel]
    headers = {"Authorization": f"Bearer {people['tokens'][people[who]]}"}
    storage = MagicMock()
    storage.exists.return_value = True
    if body is None:
        url, payload = path.format(id=ids[0]), {}
    else:
        url, payload = path, {**body, 'recording_ids': ids}
    with patch("src.services.storage.get_storage_service", return_value=storage), \
            patch("src.services.llm_config.is_configured", return_value=True), \
            patch.object(job_queue, "enqueue", return_value=7) as enqueue, \
            app.test_client() as c:
        r = c.post(url, headers=headers, json=payload)
    data = r.get_json() or {}
    code = data.get('code')
    if channel in BATCH and r.status_code == 200:
        code = data['results'][0].get('code')
    if channel in BULK and r.status_code == 200:
        code = data['skipped'][0]['code'] if data['skipped'] else None
    queued = [call.kwargs['job_type'] for call in enqueue.call_args_list]
    return r.status_code, code, queued


# (case, caller, status, shared, can_edit, refusal per route family)
# A refusal is (status, code); None means the job is queued. A bulk refusal of
# one recording answers 200, leaves it out of queued_ids and names it in
# skipped with its code; a v1 batch refusal answers 200 with the code on the
# recording's result.
NOT_FOUND = {'web': (404, 'recording_not_found'), 'generate': (404, 'recording_not_found'),
             'v1': (404, 'recording_not_found'), 'bulk': (200, 'recording_not_found'), 'batch': (200, 'not_found')}
VIEW_ONLY = {'web': (403, 'recording_reprocess_denied'), 'generate': (403, 'summary_generate_denied'),
             'v1': (403, 'permission_denied'), 'bulk': (200, 'recording_reprocess_denied'),
             'batch': (200, 'permission_denied')}
BUSY = {'web': (400, 'recording_already_processing'), 'generate': (400, 'recording_already_processing'),
        'v1': (400, 'recording_already_processing'), 'bulk': (200, 'recording_already_processing'),
        'batch': (200, 'recording_already_processing')}
CASES = [
    ('no access', 'peer', 'COMPLETED', False, False, NOT_FOUND),
    ('view only', 'peer', 'COMPLETED', True, False, VIEW_ONLY),
    ('edit access', 'peer', 'COMPLETED', True, True, None),
    ('owner', 'owner', 'COMPLETED', False, False, None),
    ('owner, failed recording', 'owner', 'FAILED', False, False, None),
    ('processing', 'owner', 'PROCESSING', False, False, BUSY),
    ('queued', 'owner', 'QUEUED', False, False, BUSY),
    ('pending', 'owner', 'PENDING', False, False, BUSY),
    ('summarizing', 'owner', 'SUMMARIZING', False, False, BUSY),
    ('stitching', 'owner', 'STITCHING', False, False, BUSY),
    ('editor, processing', 'peer', 'PROCESSING', True, True, BUSY),
]


def _family(channel):
    if channel in BULK:
        return 'bulk'
    if channel in BATCH:
        return 'batch'
    if channel == 'web_generate_summary':
        return 'generate'
    return 'v1' if channel.startswith('v1_') else 'web'


@pytest.mark.parametrize('channel', list(CHANNELS))
@pytest.mark.parametrize('case,who,status,shared,can_edit,refusal', CASES, ids=[c[0] for c in CASES])
def test_every_reprocess_route_follows_the_one_rule(people, channel, case, who, status, shared, can_edit, refusal):
    rec_id = _recording(people['owner'], status=status,
                        share_with=people['peer'] if shared else None, can_edit=can_edit)
    got_status, code, queued = _request(people, who, channel, [rec_id])
    if refusal is None:
        assert queued == [CHANNELS[channel][2]], f'{channel}: {case} was not queued ({got_status} {code})'
        assert got_status == 200, f'{channel}: {case}'
    else:
        assert queued == [], f'{channel}: {case} was queued'
        assert (got_status, code) == refusal[_family(channel)], f'{channel}: {case}'
        with app.app_context():
            rec = db.session.get(Recording, rec_id)
            assert (rec.transcription, rec.summary, rec.status) == (TRANSCRIPT, 'Old summary', status), \
                f'{channel}: {case} changed the recording'


@pytest.mark.parametrize('channel', BULK + BATCH)
def test_one_batch_cap_for_every_batch_route(people, channel):
    from src.services.reprocessing import MAX_BATCH_REPROCESS
    rec_id = _recording(people['owner'])
    ids = [rec_id] * (MAX_BATCH_REPROCESS + 1)
    status, code, queued = _request(people, 'owner', channel, ids)
    assert (status, code, queued) == (400, 'bulk_reprocess_limit', [])
    status, code, queued = _request(people, 'owner', channel, ids[:MAX_BATCH_REPROCESS])
    assert status == 200 and queued and set(queued) == {CHANNELS[channel][2]}, channel


def test_the_cap_is_one_constant():
    from src.services.reprocessing import MAX_BATCH_REPROCESS, batch_size_error
    assert MAX_BATCH_REPROCESS == 50
    assert batch_size_error(list(range(50))) is None
    assert batch_size_error(list(range(51)))['code'] == 'bulk_reprocess_limit'


def test_generate_summary_shares_the_summary_reprocess():
    """generate_summary_endpoint queues through queue_summary_reprocess, with
    its checks and the error code for a missing text model."""
    source = pathlib.Path('src/api/recordings.py').read_text(encoding='utf-8')
    body = _function_source(source, 'generate_summary_endpoint')
    assert 'queue_summary_reprocess(' in body
    assert 'job_queue' not in body
    assert 'summary_openrouter_not_configured' not in source


def test_generate_summary_without_a_text_model(people):
    rec_id = _recording(people['owner'])
    headers = {"Authorization": f"Bearer {people['tokens'][people['owner']]}"}
    with patch("src.services.llm_config.is_configured", return_value=False), \
            patch.object(job_queue, "enqueue", return_value=7) as enqueue, app.test_client() as c:
        r = c.post(f'/recording/{rec_id}/generate_summary', headers=headers, json={})
    assert (r.status_code, r.get_json()['code']) == (503, 'summary_llm_not_configured')
    enqueue.assert_not_called()


def _function_source(source, func):
    """The text of a top-level function, up to the next top-level line."""
    lines = source.split(f'def {func}(', 1)[1].split('\n')
    body = [lines[0]]
    for line in lines[1:]:
        if line and not line[0].isspace():
            break
        body.append(line)
    return '\n'.join(body)


def test_reprocess_routes_ask_the_rule():
    """No reprocess route checks access or status itself."""
    for path, funcs in (('src/api/recordings.py', ('reprocess_transcription', 'reprocess_summary',
                                                   'generate_summary_endpoint', 'bulk_reprocess')),
                        ('src/api/api_v1.py', ('start_transcription', 'start_summarization',
                                               'batch_transcribe_recordings'))):
        source = pathlib.Path(path).read_text(encoding='utf-8')
        for func in funcs:
            body = _function_source(source, func)
            assert 'reprocess_error(' in body, f'{path} {func}'
            for inline in ('has_recording_access(', 'recording.status', 'recording.user_id', '> 50'):
                assert inline not in body, f'{path} {func}: {inline}'
