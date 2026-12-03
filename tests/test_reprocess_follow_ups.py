"""The work that follows a transcript, on every path, against a processing recording.

tests/test_reprocess_rule.py covers the reprocess routes. This file covers
the other work on a transcript, which keeps the access rule of its own route
and is refused on a recording that is processing (is_processing):

- speaker identification (web and API v1): view access is enough;
- title regeneration (web and API v1) and translation: edit access;
- the summary that follows an edit (web update_transcript, web
  update_speakers, API v1 speakers/assign, and a trim through
  follow_up_summary_after_edit): the edit is saved on a processing recording
  as before, and only the summary is skipped, named in summary_skipped;
- the web bulk reprocess and the API v1 batch transcribe: every refused
  recording is named with its code;
- the batch caps: the messages name MAX_BATCH_REPROCESS and MAX_BATCH_DELETE.

SHARED-DB: users, tokens, shares and recordings are removed afterwards.
"""

import json
import os
import pathlib
import re
import secrets
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import APIToken, Event, InternalShare, Recording, User
from src.services.job_queue import job_queue
from src.utils.token_auth import hash_token

SEGMENTS = [{"speaker": "SPEAKER_00", "sentence": "We agreed to move the launch to next quarter.",
             "start_time": 0.0, "end_time": 3.0}]
TRANSCRIPT = json.dumps(SEGMENTS)
BUSY_STATUSES = ('PENDING', 'QUEUED', 'PROCESSING', 'SUMMARIZING', 'STITCHING')


@pytest.fixture
def people():
    with app.app_context():
        s = secrets.token_hex(4)
        owner = User(username=f"rf_o_{s}", email=f"rf_o_{s}@local.test", password="x")
        peer = User(username=f"rf_p_{s}", email=f"rf_p_{s}@local.test", password="x")
        db.session.add_all([owner, peer])
        db.session.commit()
        tokens = {}
        for who in (owner, peer):
            plain = f"tok-{secrets.token_urlsafe(16)}"
            db.session.add(APIToken(user_id=who.id, token_hash=hash_token(plain), name="reprocess-follow-ups"))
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
        rec = Recording(user_id=owner_id, title="Follow-up rule", status=status, original_filename="a.wav",
                        audio_path="local://a.wav", transcription=TRANSCRIPT, summary="Old summary")
        db.session.add(rec)
        db.session.commit()
        if share_with:
            db.session.add(InternalShare(recording_id=rec.id, owner_id=owner_id,
                                         shared_with_user_id=share_with, can_edit=can_edit))
            db.session.commit()
        return rec.id


def _headers(people, who):
    return {"Authorization": f"Bearer {people['tokens'][people[who]]}"}


def _call(people, who, method, url, body=None):
    """(status, body, job types queued) of one request, with the models and
    the queue mocked."""
    storage = MagicMock()
    storage.exists.return_value = True
    with patch("src.services.storage.get_storage_service", return_value=storage), \
            patch("src.services.llm_config.is_configured", return_value=True), \
            patch("src.services.llm.TRANSLATION_MODEL_CONFIGURED", True, create=True), \
            patch("src.services.speaker_identification.identify_speakers_from_transcript",
                  return_value={'SPEAKER_00': 'Jane Doe'}), \
            patch("src.services.titling.needs_ai_title", return_value=False), \
            patch("src.services.titling.compute_title", return_value="New title"), \
            patch("src.api.recordings.reindex_recording_chunks_async"), \
            patch("src.api.recordings.export_recording"), \
            patch("src.file_exporter.export_recording"), \
            patch.object(job_queue, "enqueue", return_value=7) as enqueue, \
            app.test_client() as c:
        r = getattr(c, method)(url, headers=_headers(people, who), json=body or {})
    queued = [call.kwargs.get('job_type') or (call.args[2] if len(call.args) > 2 else None)
              for call in enqueue.call_args_list]
    return r.status_code, r.get_json() or {}, queued


# ---- speaker identification, title regeneration, translation ---------------------------

# channel: (method, path, body, kind of job queued on success or None, access needed)
CHANNELS = {
    'web_identify': ('post', '/recording/{id}/auto_identify_speakers', None, None, 'view'),
    'v1_identify': ('post', '/api/v1/recordings/{id}/speakers/identify', None, None, 'view'),
    'web_title': ('post', '/recording/{id}/regenerate_title', None, None, 'edit'),
    'v1_title': ('post', '/api/v1/recordings/{id}/regenerate_title', None, None, 'edit'),
    'web_translate': ('post', '/recording/{id}/translate_transcription', {'target_language': 'German'},
                      'translate_transcription', 'edit'),
}
DENIED = {'web_identify': None, 'v1_identify': None, 'web_title': 'recording_edit_denied',
          'v1_title': 'recording_edit_denied', 'web_translate': 'recording_edit_denied'}

# (case, caller, status, shared, can_edit)
CASES = [
    ('no access', 'peer', 'COMPLETED', False, False),
    ('view only', 'peer', 'COMPLETED', True, False),
    ('edit access', 'peer', 'COMPLETED', True, True),
    ('owner', 'owner', 'COMPLETED', False, False),
    ('owner, failed recording', 'owner', 'FAILED', False, False),
] + [(f'{s.lower()}', 'owner', s, False, False) for s in BUSY_STATUSES] + [
    ('view only, processing', 'peer', 'PROCESSING', True, False),
    ('editor, processing', 'peer', 'PROCESSING', True, True),
]


def _expected(channel, who, status, shared, can_edit):
    """(status, code) of a refusal, or None when the work goes ahead."""
    if who == 'peer' and not shared:
        return 404, 'recording_not_found'
    needs_edit = CHANNELS[channel][4] == 'edit'
    if needs_edit and who == 'peer' and not can_edit:
        return 403, DENIED[channel]
    if status in BUSY_STATUSES:
        return 400, 'recording_already_processing'
    return None


@pytest.mark.parametrize('channel', list(CHANNELS))
@pytest.mark.parametrize('case,who,status,shared,can_edit', CASES, ids=[c[0] for c in CASES])
def test_work_on_a_transcript_keeps_its_access_and_waits_for_processing(people, channel, case, who, status,
                                                                         shared, can_edit):
    method, path, body, kind, _access = CHANNELS[channel]
    rec_id = _recording(people['owner'], status=status,
                        share_with=people['peer'] if shared else None, can_edit=can_edit)
    got, data, queued = _call(people, who, method, path.format(id=rec_id), body)
    refusal = _expected(channel, who, status, shared, can_edit)
    if refusal is None:
        assert got == 200, f'{channel}: {case} ({data})'
        assert queued == ([kind] if kind else []), f'{channel}: {case}'
    else:
        assert (got, data.get('code')) == refusal, f'{channel}: {case}'
        assert queued == [], f'{channel}: {case} was queued'
        with app.app_context():
            rec = db.session.get(Recording, rec_id)
            assert (rec.title, rec.transcription, rec.status) == ("Follow-up rule", TRANSCRIPT, status), \
                f'{channel}: {case} changed the recording'


@pytest.mark.parametrize('status', BUSY_STATUSES)
def test_the_queue_functions_refuse_a_processing_recording(people, status):
    from src.services.reprocessing import ReprocessError, queue_follow_up_summary, queue_translation
    rec_id = _recording(people['owner'], status=status)
    with app.app_context(), patch.object(job_queue, "enqueue", return_value=7) as enqueue:
        rec = db.session.get(Recording, rec_id)
        user = db.session.get(User, people['owner'])
        for queue in (queue_follow_up_summary, queue_translation):
            with pytest.raises(ReprocessError) as refused:
                queue(rec, user)
            assert (refused.value.code, refused.value.status) == ('recording_already_processing', 400)
        enqueue.assert_not_called()


# ---- the summary that follows an edit ------------------------------------------------

def _renamed(segments, name):
    return [{**s, 'speaker': name} for s in segments]


# channel: (method, path, body)
EDITS = {
    'web_update_transcript': ('post', '/recording/{id}/update_transcript',
                              {'transcript_data': _renamed(SEGMENTS, 'Jane Doe'), 'speaker_map': {},
                               'regenerate_summary': True}),
    'web_update_speakers': ('post', '/recording/{id}/update_speakers',
                            {'speaker_map': {'SPEAKER_00': {'name': 'Jane Doe', 'isMe': False}},
                             'regenerate_summary': True}),
    'v1_assign_speakers': ('put', '/api/v1/recordings/{id}/speakers/assign',
                           {'speaker_map': {'SPEAKER_00': 'Jane Doe'}, 'regenerate_summary': True}),
}


@pytest.mark.parametrize('channel', list(EDITS))
@pytest.mark.parametrize('status', ('COMPLETED', 'FAILED') + BUSY_STATUSES)
def test_an_edit_is_saved_and_only_its_follow_up_waits_for_processing(people, channel, status):
    method, path, body = EDITS[channel]
    rec_id = _recording(people['owner'], status=status)
    got, data, queued = _call(people, 'owner', method, path.format(id=rec_id), body)
    assert got == 200, f'{channel}: {status} ({data})'
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        assert 'Jane Doe' in rec.transcription, f'{channel}: {status}: the edit was lost'
        assert rec.status == status
    if status in BUSY_STATUSES:
        assert data['summary_queued'] is False
        assert data['summary_skipped']['code'] == 'summary_follow_up_skipped'
        assert data['summary_skipped']['error']
        assert 'summarize' not in queued, f'{channel}: {status}'
    else:
        assert data['summary_queued'] is True
        assert data['summary_skipped'] is None
        assert 'summarize' in queued, f'{channel}: {status}'


@pytest.mark.parametrize('channel', list(EDITS))
def test_an_edit_without_a_follow_up_skips_nothing(people, channel):
    method, path, body = EDITS[channel]
    rec_id = _recording(people['owner'], status='PROCESSING')
    got, data, queued = _call(people, 'owner', method, path.format(id=rec_id),
                              {**body, 'regenerate_summary': False})
    assert got == 200
    assert (data['summary_queued'], data['summary_skipped']) == (False, None)
    assert 'summarize' not in queued


@pytest.mark.parametrize('status,queued', [('COMPLETED', True), ('SUMMARIZING', False), ('QUEUED', False)])
def test_follow_up_summary_after_edit(people, status, queued):
    """The trim job asks for its follow-up summary the same way."""
    from src.services.reprocessing import follow_up_summary_after_edit
    rec_id = _recording(people['owner'], status=status)
    with app.app_context(), patch.object(job_queue, "enqueue", return_value=7) as enqueue:
        done, skipped = follow_up_summary_after_edit(db.session.get(Recording, rec_id),
                                                     db.session.get(User, people['owner']))
    assert done is queued
    assert (skipped is None) is queued
    if not queued:
        assert skipped['code'] == 'summary_follow_up_skipped'
    assert enqueue.call_count == (1 if queued else 0)


def test_every_edit_asks_for_its_follow_up_through_one_function():
    """No module but the reprocessing service calls queue_follow_up_summary:
    the edits and the trim call follow_up_summary_after_edit, which keeps the
    edit when the summary is skipped."""
    callers = []
    for path in pathlib.Path('src').rglob('*.py'):
        if path.as_posix() == 'src/services/reprocessing.py':
            continue
        text = path.read_text(encoding='utf-8')
        if 'queue_follow_up_summary(' in text:
            callers.append(path.as_posix())
    assert callers == []
    for path in ('src/api/recordings.py', 'src/services/speaker_assignment.py', 'src/services/recording_trim.py'):
        assert 'follow_up_summary_after_edit(' in pathlib.Path(path).read_text(encoding='utf-8'), path


# ---- bulk and batch: the refused recordings are named ----------------------------------

def _bulk_ids(people):
    return {
        'queued': _recording(people['owner'], share_with=people['peer'], can_edit=True),
        'view_only': _recording(people['owner'], share_with=people['peer'], can_edit=False),
        'processing': _recording(people['owner'], status='PROCESSING', share_with=people['peer'], can_edit=True),
        'invisible': _recording(people['owner']),
        'missing': 2_000_000_000,
    }


@pytest.mark.parametrize('kind', ['transcription', 'summary'])
def test_web_bulk_reprocess_names_what_it_skipped(people, kind):
    ids = _bulk_ids(people)
    got, data, queued = _call(people, 'peer', 'post', '/api/recordings/bulk-reprocess',
                              {'type': kind, 'recording_ids': list(ids.values())})
    assert got == 200
    assert data['queued_ids'] == [ids['queued']] and data['queued_count'] == 1
    skipped = {s['id']: s['code'] for s in data['skipped']}
    assert skipped == {ids['view_only']: 'recording_reprocess_denied',
                       ids['processing']: 'recording_already_processing',
                       ids['invisible']: 'recording_not_found',
                       ids['missing']: 'recording_not_found'}
    assert all(s['error'] for s in data['skipped'])
    assert len(queued) == 1


def test_web_bulk_reprocess_names_a_recording_the_queue_refused(people):
    """A refusal of the queue function (no audio) is named with its code too."""
    rec_id = _recording(people['owner'])
    storage = MagicMock()
    storage.exists.return_value = False
    with patch("src.services.storage.get_storage_service", return_value=storage), \
            patch.object(job_queue, "enqueue", return_value=7) as enqueue, app.test_client() as c:
        r = c.post('/api/recordings/bulk-reprocess', headers=_headers(people, 'owner'),
                   json={'type': 'transcription', 'recording_ids': [rec_id]})
    data = r.get_json()
    assert (r.status_code, data['queued_ids']) == (200, [])
    assert [(s['id'], s['code']) for s in data['skipped']] == [(rec_id, 'reprocess_audio_not_found')]
    enqueue.assert_not_called()


def test_v1_batch_transcribe_gives_every_refusal_its_code(people):
    ids = _bulk_ids(people)
    got, data, queued = _call(people, 'peer', 'post', '/api/v1/recordings/batch/transcribe',
                              {'recording_ids': list(ids.values())})
    assert got == 200 and (data['queued'], data['failed']) == (1, 4)
    by_id = {r['id']: r for r in data['results']}
    assert by_id[ids['queued']]['success'] is True
    assert {i: by_id[i]['code'] for i in by_id if not by_id[i]['success']} == {
        ids['view_only']: 'permission_denied', ids['processing']: 'recording_already_processing',
        ids['invisible']: 'not_found', ids['missing']: 'not_found'}
    assert all(r['error'] for r in data['results'] if not r['success'])


def test_v1_batch_transcribe_names_a_recording_the_queue_refused(people):
    rec_id = _recording(people['owner'])
    storage = MagicMock()
    storage.exists.return_value = False
    with patch("src.services.storage.get_storage_service", return_value=storage), \
            patch.object(job_queue, "enqueue", return_value=7), app.test_client() as c:
        r = c.post('/api/v1/recordings/batch/transcribe', headers=_headers(people, 'owner'),
                   json={'recording_ids': [rec_id]})
    (result,) = r.get_json()['results']
    assert (result['success'], result['code']) == (False, 'reprocess_audio_not_found')
    assert result['error']


def _function_source(source, func):
    """The text of a top-level function, up to the next top-level line."""
    lines = source.split(f'def {func}(', 1)[1].split('\n')
    body = [lines[0]]
    for line in lines[1:]:
        if line and not line[0].isspace():
            break
        body.append(line)
    return '\n'.join(body)


def test_bulk_routes_share_one_skipped_entry():
    """The bulk folder move and the bulk reprocess build skipped entries with
    the same helper (src/utils/localization.py skipped_entry)."""
    for path, func in (('src/api/folders.py', 'bulk_assign_folder'), ('src/api/recordings.py', 'bulk_reprocess')):
        body = _function_source(pathlib.Path(path).read_text(encoding='utf-8'), func)
        assert 'skipped_entry(' in body, f'{path} {func}'
        assert "'id': rec" not in body, f'{path} {func}'


# ---- the caps in the messages ------------------------------------------------------

LOCALES = sorted(pathlib.Path('static/locales').glob('*.json'))


@pytest.mark.parametrize('path', LOCALES, ids=[p.stem for p in LOCALES])
def test_the_cap_messages_take_the_cap(path):
    errors = json.loads(path.read_text(encoding='utf-8'))['server']['apiError']
    for key in ('bulk_reprocess_limit', 'bulk_delete_limit'):
        assert '{{max}}' in errors[key], f'{path.stem} {key}'
        assert not re.search(r'\d', errors[key]), f'{path.stem} {key} names a number'


@pytest.mark.parametrize('url,cap', [
    ('/api/recordings/bulk-reprocess', 'reprocess'),
    ('/api/v1/recordings/batch/transcribe', 'reprocess'),
    ('/api/recordings/bulk', 'delete'),
    ('/api/v1/recordings/batch', 'delete'),
])
def test_the_cap_message_names_the_constant(people, url, cap):
    from src.services.recording_deletion import MAX_BATCH_DELETE
    from src.services.reprocessing import MAX_BATCH_REPROCESS
    limit = MAX_BATCH_REPROCESS if cap == 'reprocess' else MAX_BATCH_DELETE
    body = {'recording_ids': list(range(1, limit + 2)), 'type': 'summary'}
    with patch("src.services.recording_deletion.may_delete_recordings", return_value=True), \
            app.test_client() as c:
        method = c.delete if cap == 'delete' else c.post
        r = method(url, headers=_headers(people, 'owner'), json=body)
    data = r.get_json()
    assert r.status_code == 400 and data['code'] == f'bulk_{cap}_limit'
    assert str(limit) in data['error'] and '{{' not in data['error']
