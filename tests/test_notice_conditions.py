"""The notices about a user's own recordings, budgets and shares
(src/services/notice_conditions.py): one producer and one place that ends
each kind."""

import os

import pytest

from src.app import app
from src.database import db
from src.models import InternalShare, Notification, Recording, User
from src.services import notice_conditions as nc
from src.services import notifications as ns


@pytest.fixture
def people():
    tag = f'nc_{os.getpid()}'
    with app.app_context():
        made = {}
        for name in ('owner', 'peer', 'other'):
            u = User(username=f'{tag}_{name}', email=f'{tag}_{name}@example.com', password='x',
                     name='Ada Owner' if name == 'owner' else None)
            db.session.add(u)
            made[name] = u
        db.session.commit()
        recs = []
        for i in range(3):
            r = Recording(user_id=made['owner'].id, title=f'Meeting {i}', status='COMPLETED')
            db.session.add(r)
            recs.append(r)
        db.session.commit()
        ids = {k: u.id for k, u in made.items()}
        ids['recordings'] = [r.id for r in recs]
    yield ids
    with app.app_context():
        users = [ids['owner'], ids['peer'], ids['other']]
        Notification.query.filter(Notification.user_id.in_(users)).delete(synchronize_session=False)
        InternalShare.query.filter(InternalShare.recording_id.in_(ids['recordings'])).delete(
            synchronize_session=False)
        Recording.query.filter(Recording.id.in_(ids['recordings'])).delete(synchronize_session=False)
        User.query.filter(User.id.in_(users)).delete(synchronize_session=False)
        db.session.commit()


def _user(uid):
    return db.session.get(User, uid)


def _active(uid, kind):
    return [n for n in ns.active_for(_user(uid)) if n.kind == kind]


def _share(owner, peer, recording_id):
    db.session.add(InternalShare(recording_id=recording_id, owner_id=owner, shared_with_user_id=peer))


# --- dismissal ------------------------------------------------------------

def test_a_dismissed_notice_stays_dismissed_while_the_condition_lasts(people):
    """A startup check raises its notice on every restart; dismissing it must
    not be undone by the next restart."""
    with app.app_context():
        ns.notify('test.kind', 'notifications.test', user_ids=[people['peer']])
        n = Notification.query.filter_by(user_id=people['peer']).one()
        ns.dismiss(_user(people['peer']), n.id)
        ns.notify('test.kind', 'notifications.test', user_ids=[people['peer']])
        assert ns.active_for(_user(people['peer'])) == []


@pytest.mark.parametrize('how', ['resolved', 'new message', 'reopen'])
def test_a_dismissed_notice_comes_back_when_there_is_news(people, how):
    with app.app_context():
        ns.notify('test.kind', 'notifications.test', user_ids=[people['peer']])
        n = Notification.query.filter_by(user_id=people['peer']).one()
        ns.dismiss(_user(people['peer']), n.id)
        if how == 'resolved':
            ns.resolve('test.kind')
        ns.notify('test.kind', 'notifications.other' if how == 'new message' else 'notifications.test',
                  user_ids=[people['peer']], reopen=(how == 'reopen'))
        assert len(ns.active_for(_user(people['peer']))) == 1
        assert ns.unread_count(_user(people['peer'])) == 1


# --- failures -------------------------------------------------------------

def test_a_failed_transcription_ends_when_the_recording_is_processed_again(people):
    rid = people['recordings'][0]
    with app.app_context():
        rec = db.session.get(Recording, rid)
        rec.status = 'FAILED'
        db.session.commit()
        nc.note_recording_failed(rec, 'transcribe')
        [notice] = _active(people['owner'], nc.KIND_RECORDING_FAILED)
        assert notice.message_key == 'notifications.transcriptionFailed'
        assert notice.link == f'/recordings/{rid}'
        assert notice.params['title'] == 'Meeting 0'

        nc.refresh_for(_user(people['owner']))
        assert _active(people['owner'], nc.KIND_RECORDING_FAILED), 'still FAILED, so still shown'

        rec.status = 'PROCESSING'
        db.session.commit()
        nc.refresh_for(_user(people['owner']))
        assert _active(people['owner'], nc.KIND_RECORDING_FAILED) == []


def test_a_failed_summary_ends_with_the_next_job_that_succeeds(people):
    """A failed summary leaves the recording COMPLETED, so its status cannot
    end the notice."""
    rid = people['recordings'][0]
    with app.app_context():
        nc.note_recording_failed(db.session.get(Recording, rid), 'summarize')
        nc.refresh_for(_user(people['owner']))
        [notice] = _active(people['owner'], nc.KIND_RECORDING_FAILED)
        assert notice.message_key == 'notifications.summaryFailed'
        nc.note_recording_succeeded(rid)
        assert _active(people['owner'], nc.KIND_RECORDING_FAILED) == []


def test_each_failure_is_news_after_a_dismissal(people):
    rid = people['recordings'][0]
    with app.app_context():
        rec = db.session.get(Recording, rid)
        nc.note_recording_failed(rec, 'summarize')
        [notice] = _active(people['owner'], nc.KIND_RECORDING_FAILED)
        ns.dismiss(_user(people['owner']), notice.id)
        nc.note_recording_failed(rec, 'summarize')
        assert len(_active(people['owner'], nc.KIND_RECORDING_FAILED)) == 1


def test_the_failure_notice_of_a_deleted_recording_ends(people):
    rid = people['recordings'][2]
    with app.app_context():
        rec = db.session.get(Recording, rid)
        rec.status = 'FAILED'
        db.session.commit()
        nc.note_recording_failed(rec, 'transcribe')
        db.session.delete(rec)
        db.session.commit()
        nc.refresh_for(_user(people['owner']))
        assert _active(people['owner'], nc.KIND_RECORDING_FAILED) == []


def test_both_failure_paths_of_the_job_queue_send_every_notice():
    """The webhook, email and in-app notice go out from one fan-out."""
    from src.services.job_queue import FairJobQueue as JobQueue
    sent = []
    queue = JobQueue.__new__(JobQueue)
    queue._emit_failure_webhook = lambda *a: sent.append('webhook')
    queue._emit_failure_email = lambda *a: sent.append('email')

    def broken(*a):
        raise RuntimeError('notice store down')
    queue._emit_failure_notice = broken
    queue._emit_failure_notices('transcribe', 1, 'boom', 'job-1')
    assert sent == ['webhook', 'email'], 'one failing channel stopped the others'

    import inspect
    source = inspect.getsource(JobQueue)
    assert source.count('self._emit_failure_notices(') == 2
    assert 'self._emit_failure_email(job_type' not in source.replace(
        "('Email', self._emit_failure_email)", '')


# --- shares ---------------------------------------------------------------

def test_one_share_raises_one_notice_with_the_recording(people):
    rid = people['recordings'][0]
    with app.app_context():
        _share(people['owner'], people['peer'], rid)
        db.session.commit()
        [notice] = _active(people['peer'], nc.KIND_SHARE_RECEIVED)
        assert notice.message_key == 'notifications.recordingShared'
        assert notice.params['name'] == 'Ada Owner'
        assert notice.params['title'] == 'Meeting 0'
        assert notice.link == f'/recordings/{rid}'
        assert _active(people['owner'], nc.KIND_SHARE_RECEIVED) == []


def test_the_shares_of_one_person_are_counted_in_one_notice(people):
    """A group tag shares many recordings in one flush; the recipient gets
    one notice per person, not one per recording."""
    with app.app_context():
        for rid in people['recordings']:
            _share(people['owner'], people['peer'], rid)
        db.session.commit()
        [notice] = _active(people['peer'], nc.KIND_SHARE_RECEIVED)
        assert notice.message_key == 'notifications.recordingsShared'
        assert notice.params['count'] == 3
        assert notice.link is None


def test_shares_in_separate_transactions_add_to_the_unread_notice(people):
    a, b, c = people['recordings']
    with app.app_context():
        _share(people['owner'], people['peer'], a)
        db.session.commit()
        _share(people['owner'], people['peer'], b)
        db.session.commit()
        [notice] = _active(people['peer'], nc.KIND_SHARE_RECEIVED)
        assert notice.params['count'] == 2

        ns.mark_read(_user(people['peer']))
        _share(people['owner'], people['peer'], c)
        db.session.commit()
        [notice] = _active(people['peer'], nc.KIND_SHARE_RECEIVED)
        assert notice.params['count'] == 1, 'a read notice kept counting'
        assert notice.read_at is None


def test_a_revoked_share_leaves_the_notice(people):
    a, b, _c = people['recordings']
    with app.app_context():
        _share(people['owner'], people['peer'], a)
        _share(people['owner'], people['peer'], b)
        db.session.commit()
        InternalShare.query.filter_by(recording_id=b, shared_with_user_id=people['peer']).delete()
        db.session.commit()
        nc.refresh_for(_user(people['peer']))
        [notice] = _active(people['peer'], nc.KIND_SHARE_RECEIVED)
        assert notice.params['count'] == 1
        assert notice.message_key == 'notifications.recordingShared'
        assert notice.link == f'/recordings/{a}'

        InternalShare.query.filter_by(recording_id=a, shared_with_user_id=people['peer']).delete()
        db.session.commit()
        nc.refresh_for(_user(people['peer']))
        assert _active(people['peer'], nc.KIND_SHARE_RECEIVED) == []


def test_every_share_path_raises_the_notice_through_the_one_hook():
    """No code path that adds a share writes a notice itself."""
    import pathlib
    for path in pathlib.Path('src').rglob('*.py'):
        if path.name == 'notice_conditions.py':
            continue
        text = path.read_text(encoding='utf-8')
        assert 'KIND_SHARE_RECEIVED' not in text and 'share.received' not in text, path


# --- budgets --------------------------------------------------------------

@pytest.fixture
def usage(monkeypatch):
    from src.services.token_tracking import token_tracker
    from src.services.transcription_tracking import transcription_tracker
    used = {'token': 0, 'transcription': 0}
    monkeypatch.setattr(token_tracker, 'get_monthly_usage', lambda uid, *a, **k: used['token'])
    monkeypatch.setattr(transcription_tracker, 'get_monthly_usage',
                        lambda uid, *a, **k: used['transcription'])
    return used


def test_a_budget_warns_at_80_percent_and_ends_under_it(people, usage):
    with app.app_context():
        user = _user(people['peer'])
        user.monthly_token_budget = 1000
        db.session.commit()

        usage['token'] = 790
        nc.refresh_for(user)
        assert _active(people['peer'], nc.KIND_TOKEN_BUDGET) == []

        usage['token'] = 810
        nc.refresh_for(user)
        [notice] = _active(people['peer'], nc.KIND_TOKEN_BUDGET)
        assert (notice.message_key, notice.level) == ('notifications.tokenBudgetWarning', 'warning')

        usage['token'] = 10  # a new month
        nc.refresh_for(user)
        assert _active(people['peer'], nc.KIND_TOKEN_BUDGET) == []


def test_a_dismissed_budget_warning_stays_away_until_the_budget_is_used_up(people, usage):
    with app.app_context():
        user = _user(people['peer'])
        user.monthly_transcription_budget = 3600
        db.session.commit()
        usage['transcription'] = 3000
        nc.refresh_for(user)
        [notice] = _active(people['peer'], nc.KIND_TRANSCRIPTION_BUDGET)
        ns.dismiss(user, notice.id)

        nc.refresh_for(user)
        assert _active(people['peer'], nc.KIND_TRANSCRIPTION_BUDGET) == []

        usage['transcription'] = 3600
        nc.refresh_for(user)
        [notice] = _active(people['peer'], nc.KIND_TRANSCRIPTION_BUDGET)
        assert (notice.message_key, notice.level) == ('notifications.transcriptionBudgetReached', 'error')


def test_a_budget_notice_ends_when_the_budget_is_removed(people, usage):
    with app.app_context():
        user = _user(people['peer'])
        user.monthly_token_budget = 100
        db.session.commit()
        usage['token'] = 100
        nc.refresh_for(user)
        assert _active(people['peer'], nc.KIND_TOKEN_BUDGET)
        user.monthly_token_budget = None
        db.session.commit()
        nc.refresh_for(user)
        assert _active(people['peer'], nc.KIND_TOKEN_BUDGET) == []


# --- the API --------------------------------------------------------------

def test_every_response_says_how_many_notices_the_menu_has(people):
    previous = app.config.get('WTF_CSRF_ENABLED')
    app.config['WTF_CSRF_ENABLED'] = False
    try:
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['_user_id'] = str(people['peer'])
            sess['_fresh'] = True
        assert client.get('/api/notifications/count').get_json() == {
            'unread_count': 0, 'active_count': 0}
        with app.app_context():
            ns.notify('test.kind', 'notifications.test', user_ids=[people['peer']])
        body = client.post('/api/notifications/read', json={}).get_json()
        assert (body['unread_count'], body['active_count']) == (0, 1)
        notice_id = client.get('/api/notifications').get_json()['notifications'][0]['id']
        body = client.delete(f'/api/notifications/{notice_id}').get_json()
        assert body['active_count'] == 0
    finally:
        app.config['WTF_CSRF_ENABLED'] = previous
