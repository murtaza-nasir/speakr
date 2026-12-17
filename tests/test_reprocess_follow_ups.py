"""The work that follows a transcript, on every path, against a processing recording.

tests/test_reprocess_rule.py covers the reprocess routes. This file covers
the other work on a transcript, which keeps the access rule of its own route
and is refused on a recording that is processing (is_processing):

- speaker identification (web and API v1): view access is enough;
- title regeneration (web and API v1) and translation: edit access;
- the summary that follows an edit (web update_transcript, web
  update_speakers, API v1 speakers/assign, and a trim through
  follow_up_summary_after_edit): the edit is saved on a processing recording
  as before, and the summary is deferred (summary_deferred) and queued when
  the processing ends (finish_processing), unless a summary job started after
  the edit; a failure, a cancel, a reset or a new reprocess drops it;
- an edit of the transcript or of the speaker names (the three web routes and
  API v1 speakers/assign) is refused with transcript_not_ready_for_edit while
  the transcription of this run will replace the transcript
  (TRANSCRIPT_NOT_READY_STATUSES), and every route that writes a transcript
  asks transcript_edit_error;
- the web bulk reprocess and the API v1 batch transcribe: every refused
  recording is named with its code;
- the batch caps: the messages name MAX_BATCH_REPROCESS, MAX_BATCH_DELETE and
  MAX_BULK_UPDATE, and the API v1 description of the batch delete names
  MAX_BATCH_DELETE.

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
NOT_READY_STATUSES = ('PENDING', 'QUEUED', 'PROCESSING', 'STITCHING')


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
        from src.models import Speaker
        from src.models.speaker_snippet import SpeakerSnippet
        speakers = [s.id for s in Speaker.query.filter(Speaker.user_id.in_(users)).all()]
        SpeakerSnippet.query.filter(SpeakerSnippet.speaker_id.in_(speakers)).delete(synchronize_session=False)
        SpeakerSnippet.query.filter(SpeakerSnippet.recording_id.in_(recs)).delete(synchronize_session=False)
        Recording.query.filter(Recording.id.in_(recs)).delete(synchronize_session=False)
        Speaker.query.filter(Speaker.user_id.in_(users)).delete(synchronize_session=False)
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

def _deferred(rec_id):
    """The user id of the summary an edit deferred on the recording, or None."""
    with app.app_context():
        return db.session.get(Recording, rec_id).follow_up_summary_user_id


def _defer(rec_id, user_id):
    with app.app_context():
        db.session.get(Recording, rec_id).follow_up_summary_user_id = user_id
        db.session.commit()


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
@pytest.mark.parametrize('status', ('COMPLETED', 'FAILED', 'SUMMARIZING'))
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
        assert data['summary_deferred']['code'] == 'summary_follow_up_deferred'
        assert data['summary_deferred']['error']
        assert 'summarize' not in queued, f'{channel}: {status}'
        assert _deferred(rec_id) == people['owner'], f'{channel}: {status}: the summary was not deferred'
    else:
        assert data['summary_queued'] is True
        assert data['summary_deferred'] is None
        assert 'summarize' in queued, f'{channel}: {status}'
        assert _deferred(rec_id) is None


@pytest.mark.parametrize('channel', list(EDITS))
def test_an_edit_without_a_follow_up_skips_nothing(people, channel):
    method, path, body = EDITS[channel]
    rec_id = _recording(people['owner'], status='SUMMARIZING')
    got, data, queued = _call(people, 'owner', method, path.format(id=rec_id),
                              {**body, 'regenerate_summary': False})
    assert got == 200
    assert (data['summary_queued'], data['summary_deferred']) == (False, None)
    assert 'summarize' not in queued
    assert _deferred(rec_id) is None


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
        assert skipped['code'] == 'summary_follow_up_deferred'
    assert enqueue.call_count == (1 if queued else 0)
    assert _deferred(rec_id) == (None if queued else people['owner'])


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


# ---- the deferred summary at the end of the processing ---------------------------------

def _summary_jobs(enqueue):
    return [call for call in enqueue.call_args_list if call.kwargs.get('job_type') == 'summarize']


def test_the_end_of_processing_queues_the_deferred_summary(people):
    """The summary job that ran during the edit read the old transcript: the
    deferred summary is queued when finish_processing ends the run, with the
    user who asked."""
    from src.tasks.processing import finish_processing
    rec_id = _recording(people['owner'], status='SUMMARIZING', share_with=people['peer'], can_edit=True)
    _defer(rec_id, people['peer'])
    with app.app_context(), patch("src.tasks.processing.llm_config.is_configured", return_value=False), \
            patch.object(job_queue, "enqueue", return_value=7) as enqueue:
        finish_processing(rec_id)
    (call,) = _summary_jobs(enqueue)
    assert (call.kwargs['recording_id'], call.kwargs['user_id']) == (rec_id, people['peer'])
    assert _deferred(rec_id) is None


def test_a_summary_that_starts_after_the_edit_takes_its_place(people):
    """A summary job that starts after the edit reads the edited transcript:
    the deferred summary is dropped, and the run ends without a second one."""
    from src.tasks.processing import generate_summary_only_task
    rec_id = _recording(people['owner'], status='SUMMARIZING')
    with app.app_context():
        db.session.get(Recording, rec_id).transcription = 'Short'
        db.session.commit()
    _defer(rec_id, people['owner'])
    with patch("src.tasks.processing.llm_config.is_configured", return_value=True), \
            patch.object(job_queue, "enqueue", return_value=7) as enqueue:
        generate_summary_only_task(app.app_context(), rec_id)
    assert _summary_jobs(enqueue) == []
    assert _deferred(rec_id) is None
    with app.app_context():
        assert db.session.get(Recording, rec_id).status == 'COMPLETED'


def test_the_deferred_summary_waits_while_the_recording_is_processing(people):
    from src.services.reprocessing import run_deferred_follow_up_summary
    rec_id = _recording(people['owner'], status='PROCESSING')
    _defer(rec_id, people['owner'])
    with app.app_context(), patch.object(job_queue, "enqueue", return_value=7) as enqueue:
        assert run_deferred_follow_up_summary(rec_id) is None
    enqueue.assert_not_called()
    assert _deferred(rec_id) == people['owner']


def test_the_deferred_summary_needs_edit_access_still(people):
    """A share revoked or made view-only while the recording was processing
    drops the summary that user asked for."""
    from src.services.reprocessing import run_deferred_follow_up_summary
    rec_id = _recording(people['owner'], share_with=people['peer'], can_edit=False)
    _defer(rec_id, people['peer'])
    with app.app_context(), patch.object(job_queue, "enqueue", return_value=7) as enqueue:
        assert run_deferred_follow_up_summary(rec_id) is None
    enqueue.assert_not_called()
    assert _deferred(rec_id) is None


def test_no_deferred_summary_no_job(people):
    from src.services.reprocessing import run_deferred_follow_up_summary
    rec_id = _recording(people['owner'])
    with app.app_context(), patch.object(job_queue, "enqueue", return_value=7) as enqueue:
        assert run_deferred_follow_up_summary(rec_id) is None
    enqueue.assert_not_called()


def test_a_reset_drops_the_deferred_summary(people):
    rec_id = _recording(people['owner'], status='QUEUED')
    _defer(rec_id, people['owner'])
    with app.test_client() as c:
        r = c.post(f'/recording/{rec_id}/reset_status', headers=_headers(people, 'owner'))
    assert r.status_code == 200
    assert _deferred(rec_id) is None


@pytest.mark.parametrize('job_type', ['summarize', 'reprocess_transcription'])
def test_a_cancel_drops_the_deferred_summary(people, job_type):
    from types import SimpleNamespace
    from src.services.job_cancel import settle_recording
    rec_id = _recording(people['owner'], status='SUMMARIZING')
    _defer(rec_id, people['owner'])
    with app.app_context(), patch.object(job_queue, "enqueue", return_value=7) as enqueue:
        rec = db.session.get(Recording, rec_id)
        settle_recording(rec, SimpleNamespace(job_type=job_type, restore_state=None, params=None), ran=True)
        db.session.commit()
    assert _summary_jobs(enqueue) == []
    assert _deferred(rec_id) is None


def test_a_failure_without_retry_drops_the_deferred_summary(people):
    from src.tasks.processing import _fail_without_retry
    rec_id = _recording(people['owner'], status='PROCESSING')
    _defer(rec_id, people['owner'])
    with app.app_context():
        _fail_without_retry(db.session.get(Recording, rec_id), 'Over budget')
    assert _deferred(rec_id) is None


def test_a_failed_job_drops_the_deferred_summary(people):
    """The job queue's final failure of a recording's job clears it before
    the recording is finished."""
    from src.models import ProcessingJob
    from src.services.job_queue import CONVERT_JOBS, MAX_RETRIES
    rec_id = _recording(people['owner'], status='PROCESSING')
    _defer(rec_id, people['owner'])
    with app.app_context():
        job = ProcessingJob(user_id=people['owner'], recording_id=rec_id, job_type='convert',
                            status='queued', retry_count=MAX_RETRIES - 1)
        db.session.add(job)
        db.session.commit()
        job_id = job.id
        try:
            for _ in range(50):
                claimed = job_queue._claim_next_job(CONVERT_JOBS, 'convert')
                if claimed is None or claimed.id == job_id:
                    break
            assert claimed is not None and claimed.id == job_id
            with patch('src.services.upload_conversion.convert_uploaded_recording',
                       side_effect=RuntimeError('the converter is gone')), \
                    patch.object(job_queue, '_emit_failure_notices'):
                job_queue._process_job(claimed)
            db.session.expire_all()
            assert db.session.get(ProcessingJob, job_id).status == 'failed'
        finally:
            ProcessingJob.query.filter_by(id=job_id).delete()
            db.session.commit()
    assert _deferred(rec_id) is None


@pytest.mark.parametrize('route,kind', [('/recording/{id}/reprocess_summary', 'reprocess_summary'),
                                        ('/recording/{id}/reprocess_transcription', 'reprocess_transcription')])
def test_a_new_reprocess_drops_the_deferred_summary(people, route, kind):
    rec_id = _recording(people['owner'])
    _defer(rec_id, people['owner'])
    got, data, queued = _call(people, 'owner', 'post', route.format(id=rec_id))
    assert got == 200 and queued == [kind], data
    assert _deferred(rec_id) is None


# ---- bulk_update_limit and the batch delete description ------------------------------------

@pytest.mark.parametrize('url,body', [
    ('/api/recordings/bulk-tags', {'tag_id': 1, 'action': 'add'}),
    ('/api/recordings/bulk-toggle', {'field': 'inbox', 'value': True}),
])
def test_the_bulk_update_cap_message_names_the_constant(people, url, body):
    from src.api.recordings import MAX_BULK_UPDATE
    with app.test_client() as c:
        r = c.post(url, headers=_headers(people, 'owner'),
                   json={**body, 'recording_ids': list(range(1, MAX_BULK_UPDATE + 2))})
    data = r.get_json()
    assert r.status_code == 400 and data['code'] == 'bulk_update_limit'
    assert str(MAX_BULK_UPDATE) in data['error'] and '{{' not in data['error']


@pytest.mark.parametrize('path', LOCALES, ids=[p.stem for p in LOCALES])
def test_the_bulk_update_cap_message_takes_the_cap(path):
    text = json.loads(path.read_text(encoding='utf-8'))['server']['apiError']['bulk_update_limit']
    assert '{{max}}' in text and not re.search(r'\d', text), path.stem


def test_the_batch_delete_description_names_the_cap():
    from src.api.api_v1 import OPENAPI_SPEC
    from src.services.recording_deletion import MAX_BATCH_DELETE
    op = OPENAPI_SPEC['paths']['/recordings/batch']['delete']
    schema = op['requestBody']['content']['application/json']['schema']
    assert schema['properties']['recording_ids']['maxItems'] == MAX_BATCH_DELETE
    assert str(MAX_BATCH_DELETE) in op['responses']['400']['description']
    assert 'bulk_delete_limit' in op['responses']['400']['description']


# ---- no transcript or speaker edit while the transcript is not ready ------------------------

ALL_EDITS = {**EDITS,
             'web_update_transcription': ('post', '/recording/{id}/update_transcription',
                                          {'transcription': json.dumps(_renamed(SEGMENTS, 'Jane Doe'))})}


@pytest.mark.parametrize('channel', list(ALL_EDITS))
@pytest.mark.parametrize('status', NOT_READY_STATUSES + ('SUMMARIZING', 'COMPLETED', 'FAILED'))
@pytest.mark.parametrize('who', ['owner', 'editor'])
def test_no_edit_while_the_transcript_is_not_ready(people, channel, status, who):
    method, path, body = ALL_EDITS[channel]
    rec_id = _recording(people['owner'], status=status, share_with=people['peer'], can_edit=True)
    got, data, queued = _call(people, 'owner' if who == 'owner' else 'peer', method, path.format(id=rec_id), body)
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        transcript, kept_status = rec.transcription, rec.status
    if status in NOT_READY_STATUSES:
        assert (got, data.get('code')) == (400, 'transcript_not_ready_for_edit'), f'{channel}: {status}'
        assert data.get('error')
        assert (transcript, kept_status) == (TRANSCRIPT, status), f'{channel}: {status} changed the recording'
        assert queued == []
        assert _deferred(rec_id) is None
    else:
        assert got == 200, f'{channel}: {status} ({data})'
        assert 'Jane Doe' in transcript, f'{channel}: {status}'


@pytest.mark.parametrize('channel', list(ALL_EDITS))
def test_the_access_checks_come_before_the_status(people, channel):
    """A view-only user and a user without access get the access answer, as before."""
    method, path, body = ALL_EDITS[channel]
    view_only = _recording(people['owner'], status='PROCESSING', share_with=people['peer'], can_edit=False)
    hidden = _recording(people['owner'], status='PROCESSING')
    got, data, _ = _call(people, 'peer', method, path.format(id=view_only), body)
    assert got == 403, channel
    got, data, _ = _call(people, 'peer', method, path.format(id=hidden), body)
    assert got == 404, channel


def test_the_edit_rule_follows_the_named_set():
    from types import SimpleNamespace
    from src.models.recording_status import (RECORDING_STATUSES, TRANSCRIPT_NOT_READY_STATUSES,
                                             TRANSCRIPT_STORED_STATUSES, TRANSCRIPTION_PENDING_STATUSES)
    from src.services.reprocessing import transcript_edit_error
    assert set(TRANSCRIPT_NOT_READY_STATUSES) == set(TRANSCRIPTION_PENDING_STATUSES) | {'STITCHING'}
    assert not set(TRANSCRIPT_NOT_READY_STATUSES) & set(TRANSCRIPT_STORED_STATUSES)
    for status in RECORDING_STATUSES:
        expected = 'transcript_not_ready_for_edit' if status in TRANSCRIPT_NOT_READY_STATUSES else None
        assert transcript_edit_error(SimpleNamespace(status=status)) == expected, status


def _route_functions():
    """(path, name, source) of every route function under src/api."""
    import ast
    for path in sorted(pathlib.Path('src/api').glob('*.py')):
        source = path.read_text(encoding='utf-8')
        lines = source.splitlines(keepends=True)
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.FunctionDef) and any(
                    isinstance(d, ast.Call) and getattr(d.func, 'attr', '') == 'route' for d in node.decorator_list):
                # The lines of the function; ast.get_source_segment splits the file again for each one.
                yield path.as_posix(), node.name, ''.join(lines[node.lineno - 1:node.end_lineno])


TRANSCRIPT_WRITES = ('recording.transcription =', 'apply_speaker_names(', 'apply_speaker_map(', 'apply_transcription_update(')


def test_every_route_that_edits_a_transcript_asks_the_edit_rule():
    """A route that writes the transcript or its speaker names asks
    transcript_edit_error. A new edit route without the check fails here."""
    editors, missing = [], []
    for path, name, body in _route_functions():
        if any(write in body for write in TRANSCRIPT_WRITES):
            editors.append(name)
            if 'transcript_edit_error(' not in body:
                missing.append(f'{path} {name}')
    assert not missing, 'Ask reprocessing.transcript_edit_error in: ' + ', '.join(missing)
    assert {'update_speakers', 'update_transcript', 'update_transcription', 'assign_speakers'} <= set(editors)
