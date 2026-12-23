"""The Jobs tab of the admin page: routes, filters, counts, privacy, queries, audit.

The list, the overview and their rules are src/services/admin_jobs.py; the
actions are src/services/job_actions.py (their architecture test is
tests/test_job_actions_owner.py, the comparison with the owner's routes
tests/test_job_actions_paths.py).

SHARED-DB: see tests/admin_jobs_support.py.
"""

import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, inspect

from tests.admin_jobs_support import (  # noqa: F401  (jobs_world is an autouse fixture)
    ago, app, client, db, fresh, group_admin, job, jobs_world, recording, user,
)
from src.models import AuditEvent, ProcessingJob, Recording, SystemSetting
from src.services import admin_jobs, audit
from src.services.job_queue import MAX_RETRIES, job_queue
from src.utils import system_settings


def _rows(response):
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def _list(admin, **params):
    query = '&'.join(f'{key}={value}' for key, value in params.items())
    return _rows(client(admin).get(f'/admin/jobs?{query}'))


def _ids(data):
    return [row['id'] for row in data['jobs']]


# --- who may use the tab ------------------------------------------------------------

def _routes(job_id):
    return [
        ('get', '/admin/jobs', None), ('get', '/admin/jobs/overview', None), ('get', f'/admin/jobs/{job_id}', None),
        ('post', f'/admin/jobs/{job_id}/retry', {}), ('post', f'/admin/jobs/{job_id}/retry-now', {}),
        ('post', f'/admin/jobs/{job_id}/cancel', {}), ('delete', f'/admin/jobs/{job_id}', None),
        ('post', '/admin/jobs/bulk', {'action': 'retry', 'ids': [job_id]}),
        ('post', '/admin/jobs/clear', {'status': 'completed', 'filters': {'user_id': 1}}),
    ]


def test_only_a_full_administrator_reaches_the_routes():
    owner = user()
    failed = job(recording(owner, status='FAILED'), status='failed', error_message='boom')
    team_admin = group_admin()
    plain = user()
    for method, url, body in _routes(failed):
        for person in (team_admin, plain):
            response = getattr(client(person), method)(url, json=body) if body is not None \
                else getattr(client(person), method)(url)
            assert response.status_code == 403, (person.username, method, url, response.status_code)
        anonymous = getattr(client(), method)(url, json=body) if body is not None else getattr(client(), method)(url)
        assert anonymous.status_code in (302, 401), (method, url, anonymous.status_code)
    # Nothing was changed by the refused requests.
    assert fresh(failed).status == 'failed'


def test_a_full_administrator_reaches_every_route():
    admin = user(admin=True)
    owner = user()
    failed = job(recording(owner, status='FAILED'), status='failed', error_message='boom')
    expected = {'/admin/jobs': 200, '/admin/jobs/overview': 200, f'/admin/jobs/{failed}': 200}
    for method, url, body in _routes(failed)[:3]:
        assert getattr(client(admin), method)(url).status_code == expected[url]
    assert client(admin).post(f'/admin/jobs/{failed}/retry', json={}).status_code == 200


def test_an_api_token_of_a_full_administrator_reads_the_list():
    from tests.audit_log_support import api_token, bearer
    admin = user(admin=True)
    plain, _ = api_token(admin)
    response = app.test_client().get('/admin/jobs', headers=bearer(plain))
    assert response.status_code == 200
    other = user()
    plain_other, _ = api_token(other)
    from flask import g
    g.pop('_login_user', None)
    assert app.test_client().get('/admin/jobs', headers=bearer(plain_other)).status_code == 403
    from src.models import APIToken
    APIToken.query.filter(APIToken.user_id.in_([admin.id, other.id])).delete()
    db.session.commit()


def test_the_tab_is_not_shown_to_a_group_administrator():
    """A group administrator is sent to the group management page, which has no Jobs tab."""
    page = client(group_admin()).get('/admin', follow_redirects=True)
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert 'data-jobs-tab' not in html and 'data-admin-jobs' not in html
    full = client(user(admin=True)).get('/admin').get_data(as_text=True)
    assert 'data-jobs-tab' in full and 'data-admin-jobs' in full


# --- privacy -----------------------------------------------------------------------------

MARK = 'ZZMARKERZZ'


def test_no_answer_holds_a_title_a_file_name_parameters_a_task_or_a_long_error():
    admin = user(admin=True)
    owner = user()
    rec = recording(owner, status='FAILED', title=f'{MARK} title', original_filename=f'{MARK}-file.wav',
                    transcription=f'{MARK} transcript', summary=f'{MARK} summary')
    secret = 'sk-' + 'a1b2c3d4e5f6g7h8i9j0' * 2
    long_error = (f'Request to https://user:{MARK}pw@asr.example/v1 failed with Authorization: Bearer {secret} '
                  f'reading /data/uploads/{MARK}/audio.wav ' + 'x' * 900)
    failed = job(rec, status='failed', error_message=long_error, retry_count=MAX_RETRIES, is_new_upload=True,
                 params=json.dumps({'initial_prompt': MARK, 'hotwords': MARK, 'language': MARK}),
                 provider_task=json.dumps({'job_id': MARK, 'base_url': 'http://asr'}),
                 restore_state=json.dumps({'v': 1, 'kind': 'summary', 'summary': MARK}))
    waiting = job(rec, job_type='summarize', status='queued', params=json.dumps({'custom_prompt': MARK}))
    answers = [
        client(admin).get('/admin/jobs').get_data(as_text=True),
        client(admin).get(f'/admin/jobs?q=rec {rec.id}').get_data(as_text=True),
        client(admin).get('/admin/jobs/overview').get_data(as_text=True),
        client(admin).get(f'/admin/jobs/{failed}').get_data(as_text=True),
        client(admin).get(f'/admin/jobs/{waiting}').get_data(as_text=True),
        client(admin).post(f'/admin/jobs/{waiting}/cancel', json={}).get_data(as_text=True),
    ]
    for text in answers:
        assert MARK not in text
        assert secret not in text
        assert 'board.wav' not in text and 'Board meeting' not in text
    detail = client(admin).get(f'/admin/jobs/{failed}').get_json()['job']
    assert len(detail['error']) <= 500
    assert detail['error'].startswith('Request to https://')
    for key in ('params', 'provider_task', 'restore_state', 'title', 'original_filename', 'error_message'):
        assert key not in detail
    listed = [row for row in _list(admin, q=f'rec {rec.id}')['jobs'] if row['id'] == failed][0]
    assert set(listed) == set(detail) - {'timeline', 'other_jobs'}


def test_the_error_is_redacted_before_it_is_cut():
    text = admin_jobs.safe_error('token=abcdef1234567890abcdef in /data/uploads/user/a.wav\n' + 'y' * 800)
    assert 'abcdef1234567890abcdef' not in text
    assert '/data/uploads/user' not in text
    assert len(text) <= 500
    assert admin_jobs.safe_error(None) is None


# --- the list: filters, counts, order and pages ---------------------------------------------

@pytest.fixture
def mixed():
    """Jobs of two users in every state."""
    admin = user(admin=True)
    ana, bo = user(prefix='ana'), user(prefix='bo')
    rec_a, rec_b, rec_c = recording(ana), recording(bo), recording(ana, status='COMPLETED')
    ids = {
        'running': job(rec_a, status='processing', started_at=ago(minutes=3)),
        'canceling': job(rec_b, job_type='summarize', status='processing', started_at=ago(minutes=1),
                         cancel_requested_at=ago(seconds=5)),
        'waiting_old': job(rec_c, job_type='summarize', status='queued', created_at=ago(minutes=20)),
        'waiting_new': job(rec_b, job_type='convert', status='queued', created_at=ago(minutes=2)),
        'retrying': job(rec_a, job_type='index_chunks', status='queued', retry_count=1,
                        retry_after_at=datetime.utcnow() + timedelta(seconds=40), created_at=ago(minutes=5)),
        'failed_temp': job(rec_b, status='failed', retry_count=MAX_RETRIES, error_message='HTTP 503',
                           completed_at=ago(minutes=30)),
        'failed_perm': job(rec_c, job_type='reprocess_summary', status='failed', retry_count=1,
                           error_message='status 401 unauthorized', completed_at=ago(hours=30)),
        'done_new': job(rec_c, job_type='translate_transcription', status='completed', completed_at=ago(minutes=10)),
        'done_old': job(rec_a, job_type='trim', status='completed', completed_at=ago(hours=5)),
    }
    return admin, ana, bo, ids


def _mine(data, ids):
    """The rows of the test, in the order of the answer."""
    wanted = set(ids.values())
    return [row['id'] for row in data['jobs'] if row['id'] in wanted]


def test_the_order_is_running_then_waiting_oldest_first_then_ended_newest_first(mixed):
    admin, ana, bo, ids = mixed
    data = _list(admin, per_page=100)
    assert _mine(data, ids) == [ids['running'], ids['canceling'], ids['waiting_old'], ids['retrying'],
                                ids['waiting_new'], ids['done_new'], ids['failed_temp'], ids['done_old'],
                                ids['failed_perm']]
    states = {row['id']: row['state'] for row in data['jobs']}
    assert states[ids['canceling']] == 'canceling' and states[ids['retrying']] == 'retrying'
    assert states[ids['waiting_old']] == 'waiting'


def test_each_status_filter_and_its_chip_count(mixed):
    admin, ana, bo, ids = mixed
    for status, expected in {
        'running': {'running', 'canceling'}, 'waiting': {'waiting_old', 'waiting_new'}, 'retrying': {'retrying'},
        'failed': {'failed_temp', 'failed_perm'}, 'completed': {'done_new', 'done_old'},
    }.items():
        data = _list(admin, status=status, user_id=ana.id)
        assert set(_ids(data)) == {ids[name] for name in expected if ids[name] in _ids(_list(admin, user_id=ana.id))}
    both = [_list(admin, user_id=person.id) for person in (ana, bo)]
    for data, person in zip(both, (ana, bo)):
        counts = data['counts']
        assert counts['all'] == len(data['jobs'])
        assert counts['all'] == sum(counts[name] for name in admin_jobs.STATUS_FILTERS)
    # The chips count under the other filters, not under the status filter.
    failed_only = _list(admin, status='failed', user_id=bo.id)
    assert failed_only['counts'] == both[1]['counts']
    assert failed_only['counts']['temporary_failed'] == 1
    assert failed_only['pagination']['total'] == 1


def test_queue_type_user_search_and_since_filters(mixed):
    admin, ana, bo, ids = mixed
    assert set(_mine(_list(admin, queue='summary'), ids)) == {ids['canceling'], ids['waiting_old'], ids['failed_perm'],
                                                              ids['done_new']}
    assert _mine(_list(admin, job_type='trim'), ids) == [ids['done_old']]
    assert set(_mine(_list(admin, user_id=bo.id), ids)) == {ids['canceling'], ids['waiting_new'], ids['failed_temp']}
    assert _mine(_list(admin, q=f"%23{ids['done_new']}"), ids) == [ids['done_new']]
    assert _mine(_list(admin, q=f"job%20{ids['done_new']}"), ids) == [ids['done_new']]
    rec_of_running = fresh(ids['running']).recording_id
    by_recording = _mine(_list(admin, q=f'rec%20{rec_of_running}'), ids)
    assert set(by_recording) == {ids['running'], ids['retrying'], ids['done_old']}
    # A day: active jobs whenever they started, ended ones of the last 24 hours.
    day = set(_mine(_list(admin, since='24h'), ids))
    assert ids['failed_perm'] not in day and ids['done_old'] in day and ids['waiting_old'] in day
    hour = set(_mine(_list(admin, since='1h'), ids))
    assert ids['done_old'] not in hour and ids['failed_temp'] in hour and ids['running'] in hour


def test_unknown_filter_values_are_ignored(mixed):
    admin, ana, bo, ids = mixed
    everything = _mine(_list(admin, per_page=100), ids)
    data = _list(admin, status='paused', queue='gpu', job_type='nope', user_id='abc', since='week', q='meeting',
                 page='x', per_page='lots')
    assert _mine(data, ids) == everything[:len(_mine(data, ids))]
    assert data['filters'] == {'status': None, 'queue': None, 'job_type': None, 'user_id': None, 'since': 'all',
                               'q': None}
    assert data['pagination']['per_page'] == admin_jobs.DEFAULT_PER_PAGE


def test_pages_are_sliced_on_the_server_and_capped_at_100(mixed):
    admin, ana, bo, ids = mixed
    first = _list(admin, user_id=ana.id, per_page=2)
    second = _list(admin, user_id=ana.id, per_page=2, page=2)
    assert len(first['jobs']) == 2 and first['pagination']['has_next']
    assert not set(_ids(first)) & set(_ids(second))
    assert _list(admin, per_page=1000)['pagination']['per_page'] == 100
    past = _list(admin, user_id=ana.id, per_page=2, page=99)
    assert past['pagination']['page'] == past['pagination']['pages']


def test_positions_follow_the_turn_order_of_each_queue():
    admin = user(admin=True)
    ana, bo = user(prefix='ana'), user(prefix='bo')
    first = job(recording(ana), status='queued', created_at=ago(minutes=9))
    second = job(recording(ana), status='queued', created_at=ago(minutes=8))
    third = job(recording(bo), status='queued', created_at=ago(minutes=7))
    places = {row['id']: row['position'] for row in _list(admin, queue='transcription', status='waiting')['jobs']}
    order = [queued.id for queued in job_queue.turn_order(['transcribe', 'reprocess_transcription', 'stitch', 'merge'])]
    assert [places[j] for j in (first, second, third)] == [order.index(j) + 1 for j in (first, second, third)]
    # Users take turns: bo's job goes before ana's second one.
    assert places[third] < places[second]


def test_the_details_show_the_timeline_and_the_other_jobs_of_the_recording(mixed):
    admin, ana, bo, ids = mixed
    detail = _rows(client(admin).get(f"/admin/jobs/{ids['failed_temp']}"))['job']
    assert [step['event'] for step in detail['timeline']] == ['queued', 'attempts_failed', 'failed']
    assert detail['timeline'][1]['count'] == MAX_RETRIES - 1
    # One count: a temporary failure ends on attempt MAX_RETRIES, after MAX_RETRIES - 1 retries.
    assert detail['attempt'] == MAX_RETRIES == detail['attempts']
    assert detail['error_kind'] == 'temporary'
    others = {row['id'] for row in detail['other_jobs']}
    assert ids['canceling'] in others and ids['waiting_new'] in others and ids['failed_temp'] not in others
    retrying = _rows(client(admin).get(f"/admin/jobs/{ids['retrying']}"))['job']
    assert [step['event'] for step in retrying['timeline']] == ['queued', 'attempts_failed', 'next_attempt']
    assert retrying['attempt'] == 2 and retrying['timeline'][2]['attempt'] == 2
    assert retrying['actions'] == {'retry': False, 'retry_now': True, 'cancel': True, 'delete': False}
    assert client(admin).get('/admin/jobs/987654321').status_code == 404


def test_the_sql_state_and_the_python_state_agree(mixed):
    admin, ana, bo, ids = mixed
    rows = db.session.query(ProcessingJob, admin_jobs._state_sql()).filter(ProcessingJob.id.in_(ids.values())).all()
    assert len(rows) == len(ids)
    for found, sql_state in rows:
        assert admin_jobs.state_of(found) == sql_state.replace('failed_temporary', 'failed')
        assert (admin_jobs.error_kind(found) == 'temporary') == (sql_state == 'failed_temporary')


# --- queries ---------------------------------------------------------------------------------

class _Statements:
    def __init__(self):
        self.count = 0
        self.texts = []

    def __call__(self, conn, cursor, statement, parameters, context, executemany):
        self.count += 1
        self.texts.append(statement.split()[0] + ' ' + ' '.join(statement.split()[1:6]))


def _count_queries(fn):
    counter = _Statements()
    event.listen(db.engine, 'before_cursor_execute', counter)
    try:
        fn()
    finally:
        event.remove(db.engine, 'before_cursor_execute', counter)
    return counter


@pytest.fixture
def many():
    """Enough jobs for four pages of 25: two running, a waiting job in every
    queue (so the page of 25 and the page of 100 hold the same queues), and
    120 ended jobs of three users."""
    admin = user(admin=True)
    people = [user(prefix=f'qc{i}') for i in range(3)]
    recs = [recording(person) for person in people]
    job(recs[0], status='processing', started_at=ago(minutes=4))
    job(recs[1], job_type='summarize', status='processing', started_at=ago(minutes=2))
    for i, job_type in enumerate(('transcribe', 'summarize', 'index_chunks', 'convert')):
        job(recording(people[i % 3]), job_type=job_type, status='queued', created_at=ago(minutes=30 - i))
    for i in range(120):
        job(recs[i % 3], job_type=('transcribe', 'summarize', 'trim')[i % 3],
            status='failed' if i % 4 == 0 else 'completed', completed_at=ago(minutes=i + 1),
            error_message='boom' if i % 4 == 0 else None)
    return admin


def test_the_list_issues_the_same_queries_for_25_and_100_jobs(many):
    admin = many
    session = client(admin)
    session.get('/admin/jobs?per_page=25')  # signs in, loads what the first request loads once
    small = _count_queries(lambda: _rows(session.get('/admin/jobs?per_page=25')))
    large = _count_queries(lambda: _rows(session.get('/admin/jobs?per_page=100')))
    filtered = _count_queries(lambda: _rows(session.get('/admin/jobs?per_page=100&status=failed&since=24h')))
    assert len(_rows(session.get('/admin/jobs?per_page=100'))['jobs']) == 100
    assert small.count == large.count, (small.texts, large.texts)
    # The user of the session, the grouped counts, the joined page and the
    # turn order of the four queues of the waiting jobs (two each).
    assert large.count <= 11, large.texts
    # Without waiting jobs on the page no turn order is read.
    assert filtered.count <= large.count - 8, filtered.texts


def test_the_overview_is_one_grouped_query(many):
    admin = many
    session = client(admin)
    session.get('/admin/jobs/overview')
    counted = _count_queries(lambda: _rows(session.get('/admin/jobs/overview')))
    grouped = [text for text in counted.texts if 'processing_job' in text or 'count' in text.lower()]
    assert counted.count <= 3, counted.texts
    assert len(grouped) <= 1, counted.texts


# --- the overview --------------------------------------------------------------------------------

def _card(**values):
    card = {'running': 0, 'waiting': 0, 'workers': 2, 'stuck': 0, 'oldest_waiting_at': None,
            'last_started_at': None, 'last_ended_at': None}
    card.update(values)
    return card


def test_the_queue_states():
    now = datetime(2026, 12, 1, 12, 0)
    minutes = lambda n: now - timedelta(minutes=n)  # noqa: E731
    assert admin_jobs.queue_state(_card(), now) == 'idle'
    assert admin_jobs.queue_state(_card(running=1), now) == 'working'
    assert admin_jobs.queue_state(_card(running=2, waiting=2, oldest_waiting_at=minutes(1), last_started_at=minutes(1)),
                                  now) == 'working'
    # More than twice the workers wait, or the oldest waits more than 10 minutes
    assert admin_jobs.queue_state(_card(running=2, waiting=5, oldest_waiting_at=minutes(1),
                                        last_started_at=minutes(1)), now) == 'backlog'
    assert admin_jobs.queue_state(_card(running=2, waiting=1, oldest_waiting_at=minutes(11),
                                        last_started_at=minutes(2)), now) == 'backlog'
    # Jobs wait, nothing started or ended for 10 minutes, and a worker is free
    assert admin_jobs.queue_state(_card(running=1, waiting=1, oldest_waiting_at=minutes(12),
                                        last_started_at=minutes(40), last_ended_at=minutes(15)), now) == 'stalled'
    # ... or the workers are busy with stuck jobs
    assert admin_jobs.queue_state(_card(running=2, stuck=1, waiting=1, oldest_waiting_at=minutes(12),
                                        last_started_at=minutes(50)), now) == 'stalled'
    # All workers busy with jobs that are not stuck: a backlog, not a stall
    assert admin_jobs.queue_state(_card(running=2, waiting=1, oldest_waiting_at=minutes(12),
                                        last_started_at=minutes(50)), now) == 'backlog'


def test_the_overview_counts_every_queue_and_the_stuck_jobs(monkeypatch):
    admin = user(admin=True)
    owner = user()
    before = _rows(client(admin).get('/admin/jobs/overview'))
    monkeypatch.setattr(system_settings, 'get', lambda key, _get=system_settings.get:
                        60 if key == 'asr_timeout_seconds' else _get(key))
    job(recording(owner), status='processing', started_at=ago(minutes=2))                    # stuck after 60 s
    job(recording(owner), job_type='summarize', status='processing', started_at=ago(minutes=20))  # 30 min: fine
    job(recording(owner), job_type='summarize', status='queued', created_at=ago(minutes=12))
    job(recording(owner), job_type='index_chunks', status='failed', completed_at=ago(hours=2))
    job(recording(owner), job_type='index_chunks', status='failed', completed_at=ago(hours=30))
    job(recording(owner), job_type='convert', status='completed', completed_at=ago(minutes=3))
    after = _rows(client(admin).get('/admin/jobs/overview'))
    cards = {card['name']: card for card in after['queues']}
    old = {card['name']: card for card in before['queues']}
    assert [card['name'] for card in after['queues']] == ['transcription', 'summary', 'index', 'convert']
    assert cards['transcription']['stuck'] - old['transcription']['stuck'] == 1
    assert cards['transcription']['stuck_after_seconds'] == 60
    assert cards['summary']['stuck'] == old['summary']['stuck']
    assert cards['summary']['waiting'] - old['summary']['waiting'] == 1
    assert cards['summary']['oldest_waiting_seconds'] >= 12 * 60
    assert cards['index']['failed_24h'] - old['index']['failed_24h'] == 1
    assert cards['convert']['completed_24h'] - old['convert']['completed_24h'] == 1
    assert cards['summary']['job_types'] == ['summarize', 'reprocess_summary', 'translate_transcription']
    assert after['totals']['failed_24h'] == sum(card['failed_24h'] for card in after['queues'])


# --- actions through the tab --------------------------------------------------------------------

def test_retry_retry_now_cancel_and_delete():
    admin = user(admin=True)
    owner = user()
    failed = job(recording(owner, status='FAILED'), status='failed', error_message='boom', retry_count=3)
    answer = _rows(client(admin).post(f'/admin/jobs/{failed}/retry', json={}))
    assert answer['result'] == 'retried' and answer['job']['state'] == 'waiting'
    assert fresh(failed).retry_count == 0 and fresh(failed).error_message is None

    waiting = job(recording(owner), job_type='summarize', status='queued', retry_count=1,
                  retry_after_at=datetime.utcnow() + timedelta(minutes=4))
    answer = _rows(client(admin).post(f'/admin/jobs/{waiting}/retry-now', json={}))
    assert answer['result'] == 'retry_now' and fresh(waiting).retry_after_at is None
    again = client(admin).post(f'/admin/jobs/{waiting}/retry-now', json={})
    assert again.status_code == 409 and again.get_json()['code'] == 'job_not_retrying'

    answer = _rows(client(admin).post(f'/admin/jobs/{waiting}/cancel', json={}))
    assert answer['result'] == 'removed' and answer['job'] is None and fresh(waiting) is None

    running = job(recording(owner, status='PROCESSING'), status='processing')
    response = client(admin).post(f'/admin/jobs/{running}/cancel', json={})
    assert response.status_code == 202 and response.get_json()['job']['state'] == 'canceling'
    assert response.get_json()['job']['actions']['cancel'] is False

    done = job(recording(owner, status='COMPLETED'), status='completed')
    assert _rows(client(admin).delete(f'/admin/jobs/{done}'))['result'] == 'deleted'
    assert fresh(done) is None


def test_deleting_a_failed_new_upload_deletes_its_recording():
    from unittest.mock import MagicMock, patch
    admin = user(admin=True)
    owner = user()
    rec = recording(owner, status='FAILED')
    failed = job(rec, status='failed', is_new_upload=True, error_message='bad file')
    detail = _rows(client(admin).get(f'/admin/jobs/{failed}'))['job']
    assert detail['is_new_upload'] is True
    storage = MagicMock()
    with patch('src.services.job_actions.get_storage_service', return_value=storage):
        answer = _rows(client(admin).delete(f'/admin/jobs/{failed}'))
    assert answer['recording_deleted'] is True
    storage.delete.assert_called_once_with('local://aj.wav', missing_ok=True)
    db.session.expire_all()
    assert db.session.get(Recording, rec.id) is None


@pytest.mark.parametrize('later', ['completed', 'transcript', 'running'])
def test_deleting_an_old_failed_upload_keeps_a_recording_that_went_on(later):
    """The failed job of the upload stays in the list after a later attempt."""
    from unittest.mock import MagicMock, patch
    owner = user()
    status = {'completed': 'COMPLETED', 'transcript': 'FAILED', 'running': 'PROCESSING'}[later]
    rec = recording(owner, status=status, transcription='The budget.' if later == 'transcript' else None)
    failed = job(rec, status='failed', is_new_upload=True, error_message='bad file')
    if later == 'running':
        job(rec, job_type='reprocess_transcription', status='processing')
    storage = MagicMock()
    with patch('src.services.job_actions.get_storage_service', return_value=storage):
        answer = _rows(client(user(admin=True)).delete(f'/admin/jobs/{failed}'))
    assert answer['recording_deleted'] is False
    assert not storage.delete.called
    db.session.expire_all()
    assert db.session.get(Recording, rec.id) is not None and fresh(failed) is None


def test_bulk_reports_what_it_did_and_skipped():
    admin = user(admin=True)
    owner = user()
    rec = recording(owner, status='FAILED')
    first = job(rec, status='failed', error_message='one', completed_at=ago(minutes=5))
    second = job(rec, status='failed', error_message='two')
    done = job(recording(owner, status='COMPLETED'), status='completed')
    answer = _rows(client(admin).post('/admin/jobs/bulk', json={'action': 'retry', 'ids': [first, second, done, 987654]}))
    assert answer['done'] == [first]
    skipped = {entry['id']: entry['code'] for entry in answer['skipped']}
    # The second has the type of the first, which is waiting again now.
    assert skipped == {second: 'recording_already_processing', done: 'job_retry_failed_only', 987654: 'job_not_found'}
    assert all(entry['error'] for entry in answer['skipped'])
    for body, code in (({'action': 'pause', 'ids': [first]}, 'job_bulk_action_invalid'),
                       ({'action': 'retry', 'ids': []}, 'job_bulk_ids_invalid'),
                       ({'action': 'retry', 'ids': list(range(1, 102))}, 'job_bulk_ids_invalid'),
                       ({'action': 'retry', 'ids': ['1']}, 'job_bulk_ids_invalid')):
        response = client(admin).post('/admin/jobs/bulk', json=body)
        assert response.status_code == 400 and response.get_json()['code'] == code


def test_clear_and_retry_the_filtered_jobs():
    admin = user(admin=True)
    ana, bo = user(prefix='ana'), user(prefix='bo')
    a_done = job(recording(ana, status='COMPLETED'), status='completed')
    b_done = job(recording(bo, status='COMPLETED'), status='completed')
    a_temp = job(recording(ana, status='FAILED'), status='failed', retry_count=MAX_RETRIES, error_message='503')
    a_perm = job(recording(ana, status='FAILED'), status='failed', retry_count=1, error_message='401')
    answer = _rows(client(admin).post('/admin/jobs/clear', json={'status': 'completed', 'filters': {'user_id': ana.id}}))
    assert answer['count'] == 1 and fresh(a_done) is None and fresh(b_done) is not None
    answer = _rows(client(admin).post('/admin/jobs/clear', json={
        'status': 'failed', 'action': 'retry', 'temporary_only': True, 'filters': {'user_id': ana.id}}))
    assert answer['done'] == [a_temp] and fresh(a_temp).status == 'queued' and fresh(a_perm).status == 'failed'
    answer = _rows(client(admin).post('/admin/jobs/clear', json={'status': 'failed', 'filters': {'user_id': ana.id}}))
    assert answer['count'] == 1 and fresh(a_perm) is None
    db.session.expire_all()
    assert Recording.query.filter_by(user_id=ana.id).count() == 3    # recordings are kept
    for body in ({'status': 'queued'}, {'status': 'completed', 'action': 'retry'}, {'status': 'failed', 'action': 'x'},
                 {'status': 'failed', 'action': 'retry', 'temporary_only': 'yes'}):
        assert client(admin).post('/admin/jobs/clear', json=body).status_code == 400


# --- audit ---------------------------------------------------------------------------------------

def _events_after(start, name):
    assert audit.flush(timeout=15)
    db.session.rollback()
    return AuditEvent.query.filter(AuditEvent.id > start, AuditEvent.event == name).order_by(AuditEvent.id).all()


def _start():
    audit.flush(timeout=15)
    db.session.rollback()
    return db.session.query(db.func.coalesce(db.func.max(AuditEvent.id), 0)).scalar()


def test_each_admin_action_is_audited_with_the_job_the_recording_and_the_owner():
    admin = user(admin=True)
    owner = user()
    rec = recording(owner, status='FAILED')
    failed = job(rec, status='failed', error_message='boom')
    start = _start()
    client(admin).post(f'/admin/jobs/{failed}/retry', json={})
    retried = _events_after(start, 'admin.job.retried')
    assert len(retried) == 1
    row = retried[0]
    assert (row.actor_user_id, row.recording_id, row.recording_owner_id, row.outcome) == (admin.id, rec.id, owner.id,
                                                                                          'success')
    assert row.details == {'job_id': failed, 'kind': 'transcribe', 'action': 'retry'}

    start = _start()
    client(admin).post(f'/admin/jobs/{failed}/retry', json={})     # not failed any more: refused
    refused = _events_after(start, 'admin.job.retried')
    assert [(r.outcome, r.details['reason']) for r in refused] == [('failed', 'job_retry_failed_only')]

    start = _start()
    client(admin).post(f'/admin/jobs/{failed}/cancel', json={})
    canceled = _events_after(start, 'admin.job.canceled')
    assert [r.details['result'] for r in canceled] == ['removed']
    assert _events_after(start, 'recording.job.canceled')

    done = job(recording(owner, status='COMPLETED'), status='completed')
    start = _start()
    client(admin).delete(f'/admin/jobs/{done}')
    deleted = _events_after(start, 'admin.job.deleted')
    assert [(r.details['job_id'], r.details['recording_deleted']) for r in deleted] == [(done, False)]

    waiting = job(recording(owner), status='queued', retry_after_at=datetime.utcnow() + timedelta(minutes=3))
    start = _start()
    client(admin).post(f'/admin/jobs/{waiting}/retry-now', json={})
    assert [r.details['action'] for r in _events_after(start, 'admin.job.retried')] == ['retry_now']

    job(recording(owner, status='COMPLETED'), status='completed')
    start = _start()
    client(admin).post('/admin/jobs/clear', json={'status': 'completed', 'filters': {'user_id': owner.id, 'since': '24h'}})
    cleared = _events_after(start, 'admin.jobs.cleared')
    assert len(cleared) == 1
    assert cleared[0].details == {'status': 'completed', 'count': 1, 'filters': ['user_id', 'since'], 'action': 'clear',
                                  'temporary_only': False}


def test_an_owner_acting_on_an_own_job_is_not_an_admin_event():
    owner = user()
    failed = job(recording(owner, status='FAILED'), status='failed', error_message='boom')
    start = _start()
    assert client(owner).post(f'/api/recordings/jobs/{failed}/retry').status_code == 200
    assert not _events_after(start, 'admin.job.retried')


def test_an_administrator_on_the_owner_route_of_another_account_is_audited():
    admin = user(admin=True)
    owner = user()
    failed = job(recording(owner, status='FAILED'), status='failed', error_message='boom')
    start = _start()
    assert client(admin).post(f'/api/recordings/jobs/{failed}/retry').status_code == 200
    assert [r.details['action'] for r in _events_after(start, 'admin.job.retried')] == ['retry']


def test_viewing_the_list_is_not_audited():
    admin = user(admin=True)
    start = _start()
    client(admin).get('/admin/jobs')
    client(admin).get('/admin/jobs/overview')
    assert audit.flush(timeout=15)
    db.session.rollback()
    assert not AuditEvent.query.filter(AuditEvent.id > start, AuditEvent.event.like('admin.job%')).count()


# --- retention (decision D2) -----------------------------------------------------------------------

def _set(key, value):
    setting = system_settings.setting(key)
    SystemSetting.set_setting(key, value, setting.description, setting.type)


def test_failed_jobs_are_kept_for_the_setting_and_completed_ones_for_a_week():
    owner = user()
    rec = recording(owner, status='COMPLETED')
    completed_kept = job(rec, job_type='reprocess_summary', status='completed', completed_at=ago(hours=150))
    completed_old = job(rec, job_type='summarize', status='completed', completed_at=ago(hours=170))
    failed_four_days = job(rec, job_type='trim', status='failed', completed_at=ago(hours=100))
    failed_eight_days = job(rec, job_type='index_chunks', status='failed', completed_at=ago(hours=200))
    assert system_settings.get('job_failed_retention_hours') == 168
    try:
        job_queue.cleanup_old_jobs()
        assert fresh(completed_old) is None
        assert fresh(completed_kept) is not None
        assert fresh(failed_four_days) is not None
        assert fresh(failed_eight_days) is None
        _set('job_failed_retention_hours', '48')
        job_queue.cleanup_old_jobs()
        assert fresh(failed_four_days) is None
        kept = job(rec, job_type='translate_transcription', status='failed', completed_at=ago(days=400))
        _set('job_failed_retention_hours', '0')
        job_queue.cleanup_old_jobs()
        assert fresh(kept) is not None
    finally:
        _set('job_failed_retention_hours', None)


# --- the index of the filters ----------------------------------------------------------------------

def test_the_indexes_are_declared_and_added_by_ledger_migration_0012(tmp_path):
    from sqlalchemy import create_engine, text
    from src.init_db import _add_processing_job_admin_indexes
    names = {index['name'] for index in inspect(db.engine).get_indexes('processing_job')}
    assert {'ix_processing_job_status_type', 'ix_processing_job_completed_at'} <= names
    # Startup ran the migration and recorded it in the ledger.
    assert db.session.execute(text("SELECT COUNT(*) FROM schema_migrations WHERE migration_id = "
                                   "'0012_processing_job_admin_indexes'")).scalar() == 1
    # An existing database without them gets them, and a second run changes nothing.
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE processing_job (id INTEGER PRIMARY KEY, status VARCHAR(20), '
                          'job_type VARCHAR(50), completed_at DATETIME)'))
        conn.execute(text("INSERT INTO processing_job (status, job_type) VALUES ('failed', 'trim')"))
    _add_processing_job_admin_indexes(engine, app)
    _add_processing_job_admin_indexes(engine, app)
    created = {index['name']: index['column_names'] for index in inspect(engine).get_indexes('processing_job')}
    assert created == {'ix_processing_job_status_type': ['status', 'job_type'],
                       'ix_processing_job_completed_at': ['completed_at']}
    with engine.connect() as conn:
        assert conn.execute(text('SELECT status, job_type FROM processing_job')).fetchall() == [('failed', 'trim')]
