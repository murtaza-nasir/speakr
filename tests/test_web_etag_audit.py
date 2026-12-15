"""A recording reopened in the web app is a view, also when the answer is 304.

The web app answers a 304 on GET /api/recordings/<id> from the copy it holds
and shows the recording, so the audit log records the view as it did before
the route had an ETag. API v1 is unchanged: a 304 there sent no content and
records nothing.
"""

from unittest import mock

import pytest

from tests.audit_log_support import (  # noqa: E402
    anonymous_client, api_token, app, audit, bearer, client_for, db, make_recording, make_user,
    max_id, names, remove_users, reset_audit_settings, rows_after, set_setting,
)

app.config['WTF_CSRF_ENABLED'] = False
app.config['TESTING'] = True


@pytest.fixture(autouse=True)
def created():
    with app.app_context():
        reset_audit_settings()
        audit.flush()
        audit.reset_memory()
        users = []
        yield users
        audit.flush()
        db.session.rollback()
        remove_users(users)


def _start():
    """The newest row id once the events of the requests so far are written."""
    assert audit.flush(timeout=15)
    return max_id()


def _later(seconds):
    """The audit clock moved on, so the window of the earlier view is over."""
    audit.reset_memory()
    now = audit._epoch()
    return mock.patch.object(audit, '_epoch', return_value=now + seconds)


def test_a_304_on_the_web_detail_route_is_recorded_as_a_view(created):
    owner = make_user(created)
    recording = make_recording(owner)
    client = client_for(owner)
    url = f'/api/recordings/{recording.id}'
    first = client.get(url)
    assert first.status_code == 200
    etag = first.headers['ETag']

    start = _start()
    with _later(audit.DEDUP_VIEW + 60):
        again = client.get(url, headers={'If-None-Match': etag})
        assert again.status_code == 304 and again.get_data() == b''
        rows = rows_after(start)
    assert names(rows) == ['recording.viewed']
    row = rows[0]
    assert (row.recording_id, row.actor_user_id, row.outcome) == (recording.id, owner.id, 'success')
    assert row.actor_kind == 'session' and row.details is None


def test_repeated_304_answers_are_one_view_per_window(created):
    owner = make_user(created)
    recording = make_recording(owner)
    client = client_for(owner)
    url = f'/api/recordings/{recording.id}'
    start = max_id()
    etag = client.get(url).headers['ETag']
    for _ in range(5):
        assert client.get(url, headers={'If-None-Match': etag}).status_code == 304
    # The 200 and the five 304 fall in one window: one row, as for six 200 answers.
    assert names(rows_after(start)) == ['recording.viewed']


def test_views_off_records_no_304_either(created):
    owner = make_user(created)
    recording = make_recording(owner)
    client = client_for(owner)
    url = f'/api/recordings/{recording.id}'
    etag = client.get(url).headers['ETag']
    set_setting('audit_log_record_views', 'false')
    start = _start()
    with _later(audit.DEDUP_VIEW + 60):
        assert client.get(url, headers={'If-None-Match': etag}).status_code == 304
        assert names(rows_after(start)) == []


def test_a_304_on_api_v1_still_records_nothing(created):
    owner = make_user(created)
    recording = make_recording(owner)
    plain, _token_id = api_token(owner, scopes='["read"]')
    url = f'/api/v1/recordings/{recording.id}'
    first = anonymous_client().get(url, headers=bearer(plain))
    assert first.status_code == 200
    etag = first.headers['ETag']

    start = _start()
    with _later(audit.DEDUP_VIEW + 60):
        again = anonymous_client().get(url, headers={**bearer(plain), 'If-None-Match': etag})
        assert again.status_code == 304
        assert [r.event for r in rows_after(start) if r.event != 'token.first_used'] == []
        # A 200 in the same later window is recorded, so the clock is not what kept the 304 out.
        assert anonymous_client().get(url, headers=bearer(plain)).status_code == 200
        assert [r.event for r in rows_after(start) if r.event != 'token.first_used'] == ['recording.viewed']
