"""Meeting calendar: the Outlook sign-in, the sync and which meetings get a bot.

Microsoft is a fake (FakeMicrosoft below) behind the real microsoft.GraphClient, so
the requests are those Speakr sends and the answers have the shape of the
token endpoint and of Graph's calendarView. The bot itself is sent through
a stand-in for meeting_bots.service.create that writes a real MeetingBot
row, so the rules of the calendar are tested without the provider; the
send path of a bot is tested in tests/test_meeting_bot_service.py.
SHARED-DB: every row a test makes belongs to users it creates, and those
are removed afterwards.
"""

import json
import logging
import os
import secrets
import sys
import uuid
from datetime import datetime, timedelta
from urllib.parse import parse_qs, parse_qsl, urlsplit

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import APIToken, AuditEvent, MeetingBot, MeetingBotRequest, User
from src.models.meeting_calendar import CalendarConnection, CalendarMeeting, CalendarSeries
from src.services.meeting_bots import service as bots
from src.services.meeting_calendar import crypto, microsoft, service
from src.utils.token_auth import hash_token
from tests.support import login_client

app.config['WTF_CSRF_ENABLED'] = False

PASSCODE = 'CalPass0de5511'
TEAMS_URL = f'https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0?context=x&p={PASSCODE}'
ZOOM_URL = f'https://us02web.zoom.us/j/81234567890?pwd={PASSCODE}'
REFRESH = 'refresh-token-' + 'r' * 20
ACCESS = 'access-token-' + 'a' * 20
NOW = datetime(2026, 12, 21, 13, 0, 0)


class FakeResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        if isinstance(self._body, (dict, list)):
            return self._body
        raise ValueError('no JSON')


class FakeMicrosoft:
    """The token endpoint and Graph. events: the calendarView items; token_error:
    an OAuth error code the token endpoint answers with."""

    def __init__(self):
        self.events = []
        self.token_error = None
        self.scope = 'https://graph.microsoft.com/Calendars.Read'
        self.calls = []
        self.graph_status = 200

    def request(self, method, url, params=None, headers=None, data=None, timeout=None, allow_redirects=True):
        self.calls.append({'method': method, 'url': url, 'params': params, 'headers': headers, 'data': data,
                           'allow_redirects': allow_redirects})
        parts = urlsplit(url)
        if parts.hostname == 'login.microsoftonline.com':
            if self.token_error:
                return FakeResponse(400, {'error': self.token_error, 'error_description': f'AADSTS {REFRESH}'})
            return FakeResponse(200, {'access_token': ACCESS, 'refresh_token': REFRESH, 'expires_in': 3600,
                                      'scope': self.scope, 'token_type': 'Bearer'})
        if parts.hostname == 'graph.microsoft.com':
            if self.graph_status != 200:
                return FakeResponse(self.graph_status, {'error': {'code': 'x'}})
            if parts.path.endswith('/me/calendar'):
                return FakeResponse(200, {'owner': {'name': 'Ana', 'address': 'ana@example.test'}})
            if parts.path.endswith('/me/calendarView'):
                skip = int((params or dict(parse_qsl(parts.query))).get('$skip', 0))
                body = {'value': self.events[skip:skip + microsoft.PAGE_SIZE]}
                if len(self.events) > skip + microsoft.PAGE_SIZE:
                    body['@odata.nextLink'] = f'{microsoft.GRAPH_URL}/me/calendarView?$skip={skip + microsoft.PAGE_SIZE}'
                return FakeResponse(200, body)
        return FakeResponse(404, {})


def graph_event(event_id, start, minutes=60, subject='Weekly', join_url=TEAMS_URL, organizer='bob@example.test',
                is_organizer=False, body='', series=None, cancelled=False, response='accepted', all_day=False,
                attendees=()):
    end = start + timedelta(minutes=minutes)
    item = {
        'id': event_id,
        'subject': subject,
        'start': {'dateTime': start.strftime('%Y-%m-%dT%H:%M:%S.0000000'), 'timeZone': 'UTC'},
        'end': {'dateTime': end.strftime('%Y-%m-%dT%H:%M:%S.0000000'), 'timeZone': 'UTC'},
        'isCancelled': cancelled,
        'isAllDay': all_day,
        'isOrganizer': is_organizer,
        'organizer': {'emailAddress': {'name': 'Bob', 'address': organizer}},
        'onlineMeeting': {'joinUrl': join_url} if join_url else None,
        'body': {'contentType': 'text', 'content': body},
        'location': {'displayName': ''},
        'seriesMasterId': series,
        'responseStatus': {'response': response},
        'attendees': list(attendees),
    }
    return item


def attendee(name, address, kind='required'):
    return {'type': kind, 'status': {'response': 'none'}, 'emailAddress': {'name': name, 'address': address}}


@pytest.fixture
def configured(monkeypatch):
    """Meeting bots (Attendee) and the Microsoft app registration are set up."""
    monkeypatch.setenv('MEETING_BOT_PROVIDER', 'attendee')
    monkeypatch.setenv('MEETING_BOT_API_URL', 'http://bots.test:8000')
    monkeypatch.setenv('MEETING_BOT_API_KEY', 'test-api-key')
    monkeypatch.setenv('MS_CALENDAR_TENANT_ID', '11111111-2222-3333-4444-555555555555')
    monkeypatch.setenv('MS_CALENDAR_CLIENT_ID', 'client-id-1')
    monkeypatch.setenv('MS_CALENDAR_CLIENT_SECRET', 'client-secret-1')
    monkeypatch.setenv('APP_BASE_URL', 'https://speakr.example.test')
    monkeypatch.delenv('MS_CALENDAR_REDIRECT_URI', raising=False)
    monkeypatch.delenv('MEETING_CALENDAR_INTERNAL_DOMAINS', raising=False)
    fake = FakeMicrosoft()
    monkeypatch.setattr(microsoft.requests, 'Session', lambda: fake)
    return fake


class Calls(list):
    """The calls of the stand-in, with its settings in .state."""


@pytest.fixture
def sent(monkeypatch):
    """Stand-in for meeting_bots.service.create: records each call and writes a
    MeetingBot row; refuse holds an api_error code to refuse with instead."""
    calls = Calls()
    state = {'refuse': None}

    def create(user, data, origin='web', occurrence=None):
        calls.append({'user_id': user.id, 'url': data['url'], 'title': data.get('title'), 'origin': origin})
        if state['refuse']:
            raise bots.MeetingBotRefused(state['refuse'], 429)
        bot = MeetingBot(user_id=user.id, provider='attendee', provider_handle='h', platform=bots.detect(data['url']),
                         meeting_url=data['url'], bot_name='Speakr recorder',
                         state='joining', started_at=datetime.utcnow(), created_at=datetime.utcnow())
        bot.requests.append(MeetingBotRequest(user_id=user.id, title=data.get('title'), origin=origin))
        db.session.add(bot)
        db.session.commit()
        return bot

    monkeypatch.setattr(bots, 'create', create)
    calls.state = state
    return calls


@pytest.fixture
def users():
    made = []

    def make(allowed=True):
        with app.app_context():
            s = uuid.uuid4().hex[:8]
            user = User(username=f'mc_{s}', email=f'mc_{s}@example.test', password='x', can_use_meeting_bot=allowed)
            db.session.add(user)
            db.session.commit()
            made.append(user.id)
            return user.id

    yield make
    with app.app_context():
        db.session.rollback()
        for uid in made:
            CalendarMeeting.query.filter_by(user_id=uid).delete()
            CalendarSeries.query.filter_by(user_id=uid).delete()
            CalendarConnection.query.filter_by(user_id=uid).delete()
            for bot in MeetingBot.query.filter_by(user_id=uid):
                db.session.delete(bot)
            APIToken.query.filter_by(user_id=uid).delete()
            AuditEvent.query.filter((AuditEvent.target_user_id == uid) | (AuditEvent.actor_user_id == uid)).delete()
            user = db.session.get(User, uid)
            if user is not None:
                db.session.delete(user)
        db.session.commit()


def connect(uid, mode='all', keyword=None):
    """A stored connection, as after the sign-in."""
    connection = CalendarConnection(user_id=uid, provider='microsoft', account_email='ana@example.test',
                                    refresh_token=crypto.encrypt(REFRESH), access_token=crypto.encrypt(ACCESS),
                                    access_token_expires_at=datetime.utcnow() + timedelta(hours=1),
                                    mode=mode, keyword=keyword, status='connected')
    db.session.add(connection)
    db.session.commit()
    return connection


def _token(uid, scopes):
    plain = f'tok-{secrets.token_urlsafe(16)}'
    with app.app_context():
        db.session.add(APIToken(user_id=uid, token_hash=hash_token(plain), name='t',
                                scopes=None if scopes is None else json.dumps(sorted(scopes))))
        db.session.commit()
    return {'Authorization': f'Bearer {plain}'}


def sync(at):
    db.session.expire_all()
    return service.sync_once(now=at)


def meeting(uid, event_id):
    db.session.expire_all()
    return CalendarMeeting.query.filter_by(user_id=uid, event_id=event_id).first()


# --- Microsoft ----------------------------------------------------------------------

def test_an_event_is_read_in_utc_with_its_links_in_order():
    item = graph_event('e1', NOW, body=f'Join: {ZOOM_URL}. Thanks', series='s1')
    item['location'] = {'displayName': 'Room 1'}
    event = microsoft.parse_event(item)
    assert event.start_at == NOW and event.end_at == NOW + timedelta(hours=1)
    assert event.link_candidates == [TEAMS_URL, ZOOM_URL]
    assert event.series_key == 's1' and event.event_id == 'e1'
    assert event.organizer_email == 'bob@example.test'


def test_the_links_of_a_long_invitation_are_limited():
    links = ' '.join(f'https://example.test/{i}' for i in range(80_000))
    event = microsoft.parse_event(graph_event('e1', NOW, body=links))
    assert len(event.link_candidates) == microsoft.MAX_LINKS
    assert event.link_candidates[0] == TEAMS_URL
    # A repeated link does not use up the limit
    repeated = 'https://example.test/a ' * 500 + 'https://example.test/b'
    assert microsoft.parse_event(graph_event('e2', NOW, body=repeated)).link_candidates[1:] == [
        'https://example.test/a', 'https://example.test/b']


def test_an_event_in_another_zone_or_without_a_start_is_skipped():
    item = graph_event('e1', NOW)
    item['start']['timeZone'] = 'W. Europe Standard Time'
    assert microsoft.parse_event(item) is None
    assert microsoft.parse_event({'id': 'x'}) is None


def test_a_paging_link_to_another_host_is_not_followed():
    assert microsoft._is_graph_link('https://graph.microsoft.com/v1.0/me/calendarView?$skip=50')
    assert not microsoft._is_graph_link('https://evil.test/v1.0/me/calendarView')
    assert not microsoft._is_graph_link('http://graph.microsoft.com/v1.0/me/calendarView')


def test_tokens_are_encrypted_and_unreadable_with_another_key():
    with app.app_context():
        stored = crypto.encrypt(REFRESH)
        assert REFRESH not in stored
        assert crypto.decrypt(stored) == REFRESH
        assert crypto.decrypt(stored, secret_key='another key') is None
        assert crypto.encrypt('') is None and crypto.decrypt(None) is None


# --- Availability ---------------------------------------------------------------------

def test_the_feature_is_hidden_without_the_app_registration(users, configured, monkeypatch):
    uid = users()
    monkeypatch.delenv('MS_CALENDAR_CLIENT_SECRET')
    response = login_client(app, uid).get('/api/meeting-calendar')
    assert response.status_code == 200 and response.get_json() == {'available': False}


def test_the_feature_is_hidden_without_the_meeting_bot_permission(users, configured):
    uid = users(allowed=False)
    assert login_client(app, uid).get('/api/meeting-calendar').get_json() == {'available': False}
    assert login_client(app, uid).get('/calendar/microsoft/connect').status_code == 302


def test_the_admin_switch_hides_the_feature(users, configured, monkeypatch):
    uid = users()
    monkeypatch.setenv('MEETING_CALENDAR_ENABLED', 'false')
    with app.app_context():
        from src.utils import system_settings
        if system_settings.get('meeting_calendar_enabled'):
            pytest.skip('a saved value of meeting_calendar_enabled overrides the environment here')
        assert service.is_enabled() is False
        assert service.sync_once(now=NOW) == 0


@pytest.mark.parametrize('allowed, set_up, offered', [
    (True, True, True), (False, True, False), (True, False, False)])
def test_the_server_decides_whether_the_account_page_has_the_tab(users, configured, monkeypatch, allowed, set_up,
                                                                 offered):
    uid = users(allowed=allowed)
    if not set_up:
        monkeypatch.delenv('MS_CALENDAR_CLIENT_SECRET')
    page = login_client(app, uid).get('/account').get_data(as_text=True)
    assert ('id="tab-calendar" class="tab"' in page) is offered
    assert ('id="content-calendar"' in page) is offered
    assert 'id="tab-webhooks"' in page and 'id="content-webhooks"' in page


# --- Connecting -------------------------------------------------------------------------

def test_connecting_asks_only_for_calendar_read_with_pkce(users, configured):
    uid = users()
    client = login_client(app, uid)
    response = client.get('/calendar/microsoft/connect')
    assert response.status_code == 302
    target = urlsplit(response.headers['Location'])
    assert target.hostname == 'login.microsoftonline.com'
    assert target.path == '/11111111-2222-3333-4444-555555555555/oauth2/v2.0/authorize'
    query = parse_qs(target.query)
    assert query['scope'] == ['offline_access https://graph.microsoft.com/Calendars.Read']
    assert query['code_challenge_method'] == ['S256'] and len(query['code_challenge'][0]) == 43
    assert query['redirect_uri'] == ['https://speakr.example.test/calendar/microsoft/callback']
    with client.session_transaction() as sess:
        pending = sess[service.SESSION_KEY]
    assert pending['state'] == query['state'][0] and pending['user_id'] == uid
    assert len(pending['verifier']) >= 43


def test_the_callback_stores_the_encrypted_tokens(users, configured):
    uid = users()
    client = login_client(app, uid)
    location = urlsplit(client.get('/calendar/microsoft/connect').headers['Location'])
    state = parse_qs(location.query)['state'][0]
    response = client.get(f'/calendar/microsoft/callback?code=auth-code-1&state={state}')
    assert response.status_code == 302
    assert response.headers['Location'].endswith('?calendar=connected#calendar')
    token_call = [c for c in configured.calls if c['url'].endswith('/oauth2/v2.0/token')][0]
    assert token_call['data']['grant_type'] == 'authorization_code'
    assert token_call['data']['code_verifier'] and token_call['data']['client_secret'] == 'client-secret-1'
    with app.app_context():
        connection = CalendarConnection.query.filter_by(user_id=uid).one()
        assert connection.account_email == 'ana@example.test' and connection.mode == 'off'
        assert REFRESH not in connection.refresh_token and ACCESS not in connection.access_token
        assert crypto.decrypt(connection.refresh_token) == REFRESH
        events = [e.event for e in AuditEvent.query.filter_by(target_user_id=uid).all()]
        assert 'calendar.connected' in events
    # The pending sign-in is used up.
    again = client.get(f'/calendar/microsoft/callback?code=auth-code-1&state={state}')
    assert again.headers['Location'].endswith('?calendar=calendar_state_invalid#calendar')


@pytest.mark.parametrize('query, code', [
    ('code=c&state=wrong', 'calendar_state_invalid'),
    ('code=c&state=%C3%A9', 'calendar_state_invalid'),
    ('error=access_denied&state={state}', 'calendar_consent_denied'),
])
def test_a_callback_that_does_not_match_is_refused(users, configured, query, code):
    uid = users()
    client = login_client(app, uid)
    state = parse_qs(urlsplit(client.get('/calendar/microsoft/connect').headers['Location']).query)['state'][0]
    response = client.get('/calendar/microsoft/callback?' + query.format(state=state))
    assert response.headers['Location'].endswith(f'?calendar={code}#calendar')
    with app.app_context():
        assert CalendarConnection.query.filter_by(user_id=uid).first() is None


def test_a_grant_without_calendar_read_is_refused(users, configured):
    uid = users()
    configured.scope = 'openid profile'
    client = login_client(app, uid)
    state = parse_qs(urlsplit(client.get('/calendar/microsoft/connect').headers['Location']).query)['state'][0]
    response = client.get(f'/calendar/microsoft/callback?code=c&state={state}')
    assert response.headers['Location'].endswith('?calendar=calendar_scope_missing#calendar')


def test_an_api_token_cannot_connect_a_calendar(users, configured):
    uid = users()
    client = app.test_client()
    for path in ('connect', 'callback?code=c&state=s'):
        response = client.get(f'/calendar/microsoft/{path}', headers=_token(uid, None))
        assert response.status_code == 403 and response.get_json()['code'] == 'browser_session_required'
    with app.app_context():
        assert CalendarConnection.query.filter_by(user_id=uid).first() is None
    assert configured.calls == []


def test_a_first_link_to_an_external_identity_removes_the_calendar(users, configured, sent):
    """The person who connected it may not be the one who signs in from now on."""
    from src.services.account_access import end_access_before_link
    uid, other = users(), users()
    configured.events = [graph_event('e1', NOW + timedelta(minutes=30))]
    with app.app_context():
        connect(uid)
        connect(other)
        sync(NOW)
        end_access_before_link(db.session.get(User, uid))
        db.session.commit()
        for model in (CalendarConnection, CalendarMeeting):
            assert model.query.filter_by(user_id=uid).count() == 0
            assert model.query.filter_by(user_id=other).count() == 1
        event = AuditEvent.query.filter_by(target_user_id=uid, event='calendar.disconnected').one()
        assert event.actor_kind == 'system' and event.details['reason'] == 'account_linked'


def _admin_saves(users, uid, body):
    admin_id = users()
    with app.app_context():
        db.session.get(User, admin_id).is_admin = True
        db.session.commit()
    response = login_client(app, admin_id).put(f'/admin/users/{uid}', json=body)
    assert response.status_code == 200, response.get_data(as_text=True)
    return admin_id


def _stored(uid):
    db.session.expire_all()
    return [model.query.filter_by(user_id=uid).count() for model in (CalendarConnection, CalendarMeeting, CalendarSeries)]


def test_the_calendar_goes_with_the_permission_for_meeting_bots(users, configured, sent):
    uid, other = users(), users()
    configured.events = [graph_event('e1', NOW + timedelta(minutes=30), series='s1')]
    with app.app_context():
        for user_id in (uid, other):
            connect(user_id)
            db.session.add(CalendarSeries(user_id=user_id, series_key='s1', not_admitted_count=1))
        sync(NOW)
        assert _stored(uid) == _stored(other) == [1, 1, 1]
    # A save that leaves the permission as it is keeps the connection
    _admin_saves(users, uid, {'can_use_meeting_bot': True})
    _admin_saves(users, uid, {'can_use_voice_identify': False})
    with app.app_context():
        assert _stored(uid) == [1, 1, 1]
    admin_id = _admin_saves(users, uid, {'can_use_meeting_bot': False})
    with app.app_context():
        assert _stored(uid) == [0, 0, 0]
        assert _stored(other) == [1, 1, 1]
        event = AuditEvent.query.filter_by(target_user_id=uid, event='calendar.disconnected').one()
        assert (event.actor_user_id, event.details['reason']) == (admin_id, 'permission_withdrawn')
    # Without a connection there is nothing to record
    _admin_saves(users, uid, {'can_use_meeting_bot': False})
    with app.app_context():
        assert AuditEvent.query.filter_by(target_user_id=uid, event='calendar.disconnected').count() == 1


def test_a_sign_in_that_ends_after_the_permission_stores_nothing(users, configured, monkeypatch):
    uid = users()
    client = login_client(app, uid)
    state = parse_qs(urlsplit(client.get('/calendar/microsoft/connect').headers['Location']).query)['state'][0]
    real = configured.request

    def withdrawn_meanwhile(method, url, **kwargs):
        with db.engine.begin() as conn:
            conn.execute(User.__table__.update().where(User.__table__.c.id == uid).values(can_use_meeting_bot=False))
        return real(method, url, **kwargs)

    monkeypatch.setattr(configured, 'request', withdrawn_meanwhile)
    client.get(f'/calendar/microsoft/callback?code=c&state={state}')
    with app.app_context():
        assert _stored(uid) == [0, 0, 0]


def test_deleting_the_account_removes_its_calendar(users, configured, sent):
    uid = users()
    configured.events = [graph_event('e1', NOW + timedelta(minutes=30), series='s1')]
    with app.app_context():
        connect(uid)
        sync(NOW)
        db.session.add(CalendarSeries(user_id=uid, series_key='s1', not_admitted_count=1))
        db.session.commit()
        db.session.delete(db.session.get(User, uid))
        db.session.commit()
        for model in (CalendarConnection, CalendarMeeting, CalendarSeries):
            assert model.query.filter_by(user_id=uid).count() == 0


# --- The migration ----------------------------------------------------------------------

CALENDAR_TABLES = ('calendar_connection', 'calendar_meeting', 'calendar_series')


def _calendar_schema(engine):
    from sqlalchemy import inspect
    inspector = inspect(engine)
    return {table: (sorted(c['name'] for c in inspector.get_columns(table)),
                    sorted(i['name'] for i in inspector.get_indexes(table)),
                    sorted(u['name'] or '' for u in inspector.get_unique_constraints(table)))
            for table in CALENDAR_TABLES}


def _migrate(engine):
    from src.init_db import _add_meeting_calendar_schema
    from src.utils.database import run_once
    return run_once(engine, '0020_meeting_calendar', lambda eng: _add_meeting_calendar_schema(eng, app))


def test_the_migration_adds_the_tables_to_a_database_without_them(tmp_path):
    from sqlalchemy import create_engine, inspect
    expected = create_engine(f'sqlite:///{tmp_path}/new.db')
    db.metadata.create_all(expected)
    engine = create_engine(f'sqlite:///{tmp_path}/old.db')
    db.metadata.create_all(engine, tables=[t for t in db.metadata.tables.values() if t.name not in CALENDAR_TABLES])
    assert not set(CALENDAR_TABLES) & set(inspect(engine).get_table_names())
    _migrate(engine)
    assert _calendar_schema(engine) == _calendar_schema(expected)


def test_the_migration_leaves_existing_tables_and_their_rows_alone(tmp_path):
    """create_all() has built the tables before the migration runs, and a
    database may have them for longer, with other ids in its ledger."""
    from sqlalchemy import create_engine, text
    from src.utils.database import run_once
    engine = create_engine(f'sqlite:///{tmp_path}/filled.db')
    db.metadata.create_all(engine)
    for migration_id in ('0018_meeting_calendar', '0019_meeting_calendar_people'):
        run_once(engine, migration_id, lambda eng: None)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO calendar_connection (user_id, provider, mode, status, refresh_token, "
                          "created_at, updated_at) VALUES (7, 'microsoft', 'all', 'connected', 'encrypted', "
                          "'2026-12-21 12:00:00', '2026-12-21 12:00:00')"))
        conn.execute(text("INSERT INTO calendar_meeting (user_id, event_id, series_key, title, organizer_name, "
                          "attendee_names, start_at, is_organizer, organizer_internal, has_keyword, choice, state, "
                          "created_at) VALUES (7, 'e1', 's1', 'Weekly', 'Bob', '[\"Dora\"]', '2026-12-21 13:00:00', "
                          "0, 1, 0, 'on', 'scheduled', '2026-12-21 12:00:00')"))
        conn.execute(text("INSERT INTO calendar_series (user_id, series_key, not_admitted_count) VALUES (7, 's1', 2)"))

    def rows():
        with engine.connect() as conn:
            return {t: [tuple(r) for r in conn.execute(text(f'SELECT * FROM {t}'))] for t in CALENDAR_TABLES}

    before = _calendar_schema(engine), rows()
    _migrate(engine)
    _migrate(engine)
    assert (_calendar_schema(engine), rows()) == before
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM schema_migrations "
                                 "WHERE migration_id = '0020_meeting_calendar'")).scalar() == 1


def test_the_migration_adds_the_accepted_column_to_tables_without_it(tmp_path):
    from sqlalchemy import create_engine, text
    engine = create_engine(f'sqlite:///{tmp_path}/earlier.db')
    db.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text('ALTER TABLE calendar_meeting DROP COLUMN accepted'))
        conn.execute(text("INSERT INTO calendar_meeting (user_id, event_id, series_key, start_at, is_organizer, "
                          "organizer_internal, has_keyword, choice, state, created_at) VALUES (7, 'e1', 's1', "
                          "'2026-12-21 13:00:00', 0, 0, 0, 'auto', 'scheduled', '2026-12-21 12:00:00')"))
    _migrate(engine)
    with engine.connect() as conn:
        assert conn.execute(text('SELECT accepted FROM calendar_meeting')).scalar() == 0


def test_settings_choice_and_disconnect(users, configured):
    uid = users()
    with app.app_context():
        connect(uid, mode='off')
    client = login_client(app, uid)
    assert client.put('/api/meeting-calendar/settings', json={'mode': 'nonsense'}).status_code == 400
    assert client.put('/api/meeting-calendar/settings', json={'keyword': 'x' * 51}).status_code == 400
    answer = client.put('/api/meeting-calendar/settings', json={'mode': 'keyword', 'keyword': ' #rec '}).get_json()
    assert answer['connection']['mode'] == 'keyword' and answer['connection']['keyword'] == '#rec'
    assert REFRESH not in json.dumps(answer) and ACCESS not in json.dumps(answer)
    assert client.put('/api/meeting-calendar/meetings/999999999', json={'choice': 'on'}).status_code == 404
    assert client.delete('/api/meeting-calendar').status_code == 200
    assert client.delete('/api/meeting-calendar').status_code == 404
    with app.app_context():
        assert CalendarConnection.query.filter_by(user_id=uid).first() is None
        events = [e.event for e in AuditEvent.query.filter_by(target_user_id=uid).all()]
        assert 'calendar.settings_changed' in events and 'calendar.disconnected' in events


# --- The decision ------------------------------------------------------------------------

@pytest.mark.parametrize('mode, fields, expected', [
    ('off', {}, False),
    ('all', {}, True),
    ('organizer', {'is_organizer': False}, False),
    ('organizer', {'is_organizer': True}, True),
    ('internal_organizer', {'organizer_internal': True}, True),
    ('internal_organizer', {'organizer_internal': False}, False),
    ('keyword', {'has_keyword': True}, True),
    ('keyword', {'has_keyword': False}, False),
    ('off', {'choice': 'on'}, True),
    ('all', {'choice': 'off'}, False),
    ('all', {'platform': None}, False),
    # An invitation that the user has not accepted.
    ('all', {'accepted': False}, False),
    ('all', {'accepted': False, 'is_organizer': True}, True),
    ('keyword', {'accepted': False, 'has_keyword': True}, False),
    ('internal_organizer', {'accepted': False, 'organizer_internal': True}, False),
    ('internal_organizer', {'accepted': False, 'organizer_internal': True, 'is_organizer': True}, True),
    ('internal_organizer', {'accepted': False, 'organizer_internal': True, 'choice': 'on'}, True),
    ('all', {'accepted': False, 'choice': 'on'}, True),
])
def test_which_meetings_get_a_bot(mode, fields, expected):
    values = dict(platform='teams', choice='auto', is_organizer=False, organizer_internal=False, has_keyword=False,
                  accepted=True)
    values.update(fields)
    row = CalendarMeeting(**values)
    assert service.decide(CalendarConnection(mode=mode), row, False)[0] is expected


@pytest.mark.parametrize('response, joins', [
    ('accepted', True), ('tentativelyAccepted', True), ('notResponded', False), ('none', False), (None, False)])
def test_an_invitation_from_outside_gets_a_bot_only_when_accepted(users, configured, sent, response, joins):
    uid = users()
    configured.events = [graph_event('e1', NOW, organizer='stranger@elsewhere.test', response=response)]
    with app.app_context():
        connection = connect(uid, mode='all')
        sync(NOW - timedelta(seconds=30))
        assert len(sent) == (1 if joins else 0)
        row = meeting(uid, 'e1')
        assert row.accepted is joins
        if not joins:
            assert service.decide(connection, row, False) == (False, 'not_accepted')


@pytest.mark.parametrize('response, joins', [('accepted', True), ('tentativelyAccepted', True), ('none', False)])
def test_an_invitation_from_inside_gets_a_bot_only_when_accepted(users, configured, sent, response, joins):
    uid = users()
    configured.events = [graph_event('e1', NOW, organizer='carla@example.test', response=response)]
    with app.app_context():
        connection = connect(uid, mode='internal_organizer')
        sync(NOW - timedelta(seconds=30))
        row = meeting(uid, 'e1')
        assert row.organizer_internal and len(sent) == (1 if joins else 0)
        if not joins:
            assert service.decide(connection, row, False) == (False, 'not_accepted')


@pytest.mark.parametrize('address, domains', [
    ('ana@example.test', ['example.test']), ('ana@outlook.com', []), ('ana@Gmail.com', [])])
def test_a_public_mail_service_is_no_organization(monkeypatch, address, domains):
    monkeypatch.delenv('MEETING_CALENDAR_INTERNAL_DOMAINS', raising=False)
    assert service.internal_domains(CalendarConnection(account_email=address)) == domains


def test_no_write_is_open_while_microsoft_is_asked(users, configured, sent, monkeypatch):
    """An open write locks an SQLite database for the whole app."""
    uid = users()
    states = []
    events = microsoft.GraphClient.events

    def watched(self, *args):
        pending = bool(db.session.new or db.session.dirty or db.session.deleted)
        writing = (db.engine.dialect.name == 'sqlite'
                   and db.session.connection().connection.dbapi_connection.in_transaction)
        states.append((pending, writing))
        return events(self, *args)

    monkeypatch.setattr(microsoft.GraphClient, 'events', watched)
    configured.events = [graph_event('e1', NOW)]
    with app.app_context():
        connect(uid, mode='all')
        assert sync(NOW - timedelta(seconds=30)) == 1
        # The bot was not admitted, so the next pass has an outcome to write.
        bot = db.session.get(MeetingBot, meeting(uid, 'e1').bot_id)
        bot.state, bot.failure_reason = 'failed', 'not_admitted'
        db.session.commit()
        sync(NOW + timedelta(minutes=5))
        assert meeting(uid, 'e1').state == 'not_admitted'
    assert states == [(False, False), (False, False)]


def test_the_outcome_of_one_meeting_is_kept_when_the_bot_of_the_next_is_refused(users, configured, sent, monkeypatch):
    uid = users()
    seen = []

    def refuse(user, data, origin='web', occurrence=None):
        seen.append(db.engine.dialect.name == 'sqlite'
                    and db.session.connection().connection.dbapi_connection.in_transaction)
        raise bots.MeetingBotRefused('provider_error', 502)

    monkeypatch.setattr(bots, 'create', refuse)
    with app.app_context():
        connect(uid, mode='all')
        # The first meeting is past the time for a bot, the second is due.
        configured.events = [graph_event('late', NOW - timedelta(minutes=20)), graph_event('due', NOW)]
        sync(NOW)
        db.session.expire_all()
        assert meeting(uid, 'late').state == 'missed'
        assert (meeting(uid, 'due').state, meeting(uid, 'due').reason) == ('scheduled', 'provider_error')
    assert seen == [False]


def test_a_paused_series_gets_no_bot_unless_switched_on():
    row = CalendarMeeting(platform='teams', choice='auto')
    assert service.decide(CalendarConnection(mode='all'), row, True) == (False, 'series_paused')
    row.choice = 'on'
    assert service.decide(CalendarConnection(mode='all'), row, True)[0] is True


# --- The sync -----------------------------------------------------------------------------

def test_the_bot_is_sent_once_shortly_before_the_start(users, configured, sent, caplog):
    uid = users()
    start = NOW + timedelta(minutes=10)
    configured.events = [graph_event('e1', start, subject='Planning')]
    caplog.set_level(logging.DEBUG)
    with app.app_context():
        connect(uid)
        assert sync(NOW) == 0
        row = meeting(uid, 'e1')
        assert row.state == 'scheduled' and row.platform == 'teams' and row.title == 'Planning'
        assert sync(start - timedelta(seconds=50)) == 1
        assert sent == [{'user_id': uid, 'url': TEAMS_URL, 'title': 'Planning', 'origin': 'calendar'}]
        row = meeting(uid, 'e1')
        assert row.state == 'sent' and row.bot_id is not None
        assert sync(start) == 0 and len(sent) == 1
        view = service.config_for(db.session.get(User, uid), now=start)
        assert view['meetings'][0]['state'] == 'sent'
        assert PASSCODE not in json.dumps(view)
        assert not any(c.name == 'link' for c in CalendarMeeting.__table__.columns)
    assert PASSCODE not in caplog.text and REFRESH not in caplog.text and ACCESS not in caplog.text


def test_a_meeting_the_mode_leaves_out_gets_no_bot(users, configured, sent):
    uid = users()
    start = NOW + timedelta(seconds=30)
    configured.events = [graph_event('mine', start, is_organizer=True), graph_event('theirs', start)]
    with app.app_context():
        connect(uid, mode='organizer')
        sync(NOW)
        assert [c['url'] for c in sent] == [TEAMS_URL]
        assert meeting(uid, 'theirs').state == 'scheduled'


def test_the_keyword_and_the_internal_organizer(users, configured, sent):
    uid = users()
    start = NOW + timedelta(seconds=30)
    configured.events = [
        graph_event('kw', start, body='Agenda #Speakr please', organizer='x@other.test'),
        graph_event('internal', start, organizer='carla@example.test'),
        graph_event('external', start, organizer='x@other.test'),
    ]
    with app.app_context():
        connect(uid, mode='keyword')
        sync(NOW - timedelta(minutes=5))
        assert meeting(uid, 'kw').has_keyword and not meeting(uid, 'internal').has_keyword
        assert meeting(uid, 'internal').organizer_internal and not meeting(uid, 'external').organizer_internal
        sync(NOW)
        assert len(sent) == 1


def test_a_meeting_without_a_known_link_gets_none(users, configured, sent):
    uid = users()
    configured.events = [graph_event('e1', NOW + timedelta(seconds=30), join_url=None,
                                     body='Dial in: https://evil.test/meet/123')]
    with app.app_context():
        connect(uid)
        sync(NOW)
        assert meeting(uid, 'e1').platform is None and sent == []


def test_a_moved_meeting_is_sent_again_at_its_new_start(users, configured, sent):
    uid = users()
    start = NOW + timedelta(seconds=30)
    configured.events = [graph_event('e1', start)]
    with app.app_context():
        connect(uid)
        sync(NOW)
        assert len(sent) == 1
        later = NOW + timedelta(hours=2)
        configured.events = [graph_event('e1', later)]
        sync(NOW + timedelta(minutes=1))
        row = meeting(uid, 'e1')
        assert row.state == 'scheduled' and row.start_at == later and len(sent) == 1
        sync(later - timedelta(seconds=30))
        assert len(sent) == 2


def test_cancelled_declined_and_removed_meetings_get_none(users, configured, sent):
    uid = users()
    start = NOW + timedelta(minutes=30)
    configured.events = [graph_event('cancel', start), graph_event('remove', start), graph_event('decline', start)]
    with app.app_context():
        connect(uid)
        sync(NOW)
        configured.events = [graph_event('cancel', start, cancelled=True),
                             graph_event('decline', start, response='declined')]
        sync(NOW + timedelta(minutes=1))
        assert meeting(uid, 'cancel').state == 'cancelled'
        assert (meeting(uid, 'decline').state, meeting(uid, 'decline').reason) == ('cancelled', 'declined')
        assert (meeting(uid, 'remove').state, meeting(uid, 'remove').reason) == ('cancelled', 'removed')
        sync(start)
        assert sent == []


def test_a_full_week_is_read_and_listed(users, configured, sent, monkeypatch):
    monkeypatch.setenv('MEETING_CALENDAR_LOOKAHEAD_HOURS', '168')
    uid = users()
    configured.events = [graph_event(f'w{i:03}', NOW + timedelta(minutes=30 + 30 * i)) for i in range(300)]
    with app.app_context():
        connect(uid, mode='off')
        sync(NOW)
        listed = service.config_for(db.session.get(User, uid), now=NOW)['meetings']
        assert len(listed) == 300
        assert [m['start_at'] for m in listed] == sorted(m['start_at'] for m in listed)


def test_meetings_behind_a_cut_off_read_are_not_taken_for_removed(users, configured, sent, monkeypatch):
    uid = users()
    events = [graph_event(f'c{i}', NOW + timedelta(minutes=30 + i)) for i in range(microsoft.PAGE_SIZE + 10)]
    configured.events = events
    with app.app_context():
        connect(uid, mode='off')
        sync(NOW)
        monkeypatch.setattr(microsoft, 'MAX_PAGES', 1)
        sync(NOW + timedelta(minutes=1))
        assert meeting(uid, events[-1]['id']).state == 'scheduled'


@pytest.mark.parametrize('value, hours', [(None, 12), ('48', 48), ('168', 168), ('500', 168), ('0', 1), ('x', 12)])
def test_the_look_ahead_is_at_most_a_week(monkeypatch, value, hours):
    if value is None:
        monkeypatch.delenv('MEETING_CALENDAR_LOOKAHEAD_HOURS', raising=False)
    else:
        monkeypatch.setenv('MEETING_CALENDAR_LOOKAHEAD_HOURS', value)
    assert service.lookahead_hours() == hours


# --- People ----------------------------------------------------------------------------

def test_people_are_named_once_without_the_organizer_and_without_rooms():
    event = microsoft.parse_event(graph_event('e1', NOW, attendees=[
        attendee('Bob', 'BOB@example.test'), attendee('Doe,  Ana', 'ana@example.test'),
        attendee('Doe, Ana', 'Ana@Example.test', 'optional'), attendee('', 'carl@example.test'),
        attendee('Room 1', 'room1@example.test', 'resource'), attendee(None, None), 'broken', None]))
    assert event.organizer_name == 'Bob'
    assert event.attendees == ['Doe, Ana', 'carl@example.test']


def test_an_event_without_people_is_read():
    item = graph_event('e1', NOW)
    item['organizer'] = None
    item['attendees'] = None
    event = microsoft.parse_event(item)
    assert (event.organizer_name, event.attendees) == (None, [])


def test_a_stored_meeting_gets_its_people_at_the_next_read_and_loses_them_with_the_connection(
        users, configured, sent, caplog):
    uid = users()
    people = [attendee('Dora Attendee', 'dora@example.test')]
    configured.events = [graph_event('e1', NOW + timedelta(minutes=30), attendees=people)]
    with app.app_context():
        connect(uid, mode='off')
        sync(NOW)
        row = meeting(uid, 'e1')
        row.organizer_name = row.attendee_names = None
        db.session.commit()
        user = db.session.get(User, uid)
        assert service.config_for(user, now=NOW)['meetings'][0]['attendees'] == []
        with caplog.at_level(logging.DEBUG):
            sync(NOW + timedelta(minutes=1))
        listed = service.config_for(db.session.get(User, uid), now=NOW)['meetings'][0]
        assert (listed['organizer'], listed['attendees']) == ('Bob', ['Dora Attendee'])
        configured.events[0]['attendees'] = []
        sync(NOW + timedelta(minutes=2))
        assert meeting(uid, 'e1').attendees == []
        assert service.disconnect(db.session.get(User, uid))
        assert CalendarMeeting.query.filter_by(user_id=uid).count() == 0
        events = AuditEvent.query.filter((AuditEvent.target_user_id == uid) | (AuditEvent.actor_user_id == uid)).all()
        assert 'Dora' not in caplog.text and 'dora@' not in caplog.text
        assert all('Dora' not in str(e.details) for e in events)


def test_a_refusal_that_can_pass_is_tried_again_until_after_the_start(users, configured, sent):
    uid = users()
    start = NOW + timedelta(seconds=30)
    configured.events = [graph_event('e1', start)]
    sent.state['refuse'] = 'limit_user'
    with app.app_context():
        connect(uid)
        sync(NOW)
        row = meeting(uid, 'e1')
        assert (row.state, row.reason) == ('scheduled', 'limit_user')
        sync(start + timedelta(minutes=5))
        assert len(sent) == 2
        sync(start + timedelta(minutes=service.JOIN_LATE_MINUTES))
        row = meeting(uid, 'e1')
        assert (row.state, row.reason) == ('missed', 'limit_user') and len(sent) == 2


def test_a_permanent_refusal_ends_as_missed(users, configured, sent):
    uid = users()
    configured.events = [graph_event('e1', NOW + timedelta(seconds=30))]
    sent.state['refuse'] = 'quota'
    with app.app_context():
        connect(uid)
        sync(NOW)
        row = meeting(uid, 'e1')
        assert (row.state, row.reason) == ('missed', 'quota')


def test_three_refusals_in_a_row_pause_the_series(users, configured, sent):
    uid = users()
    with app.app_context():
        connect(uid)
        for week in range(3):
            start = NOW + timedelta(days=7 * week, seconds=30)
            configured.events = [graph_event(f'occ{week}', start, series='series-1')]
            sync(start - timedelta(seconds=30))
            row = meeting(uid, f'occ{week}')
            bot = db.session.get(MeetingBot, row.bot_id)
            bot.state, bot.failure_reason, bot.ended_at = 'failed', 'not_admitted', datetime.utcnow()
            db.session.commit()
            sync(start + timedelta(hours=2))
            assert meeting(uid, f'occ{week}').state == 'not_admitted'
        series = CalendarSeries.query.filter_by(user_id=uid, series_key='series-1').one()
        assert series.paused and series.not_admitted_count == 3
        assert 'calendar.series_paused' in [e.event for e in AuditEvent.query.filter_by(target_user_id=uid).all()]
        start = NOW + timedelta(days=21, seconds=30)
        configured.events = [graph_event('occ3', start, series='series-1')]
        sync(start - timedelta(seconds=30))
        row = meeting(uid, 'occ3')
        assert row.state == 'scheduled' and row.reason == 'series_paused' and len(sent) == 3
        view = login_client(app, uid).put(f'/api/meeting-calendar/meetings/{row.id}', json={'choice': 'on'})
        assert view.status_code == 200
        db.session.expire_all()
        assert not CalendarSeries.query.filter_by(user_id=uid, series_key='series-1').one().paused
        sync(start)
        assert len(sent) == 4


def test_a_recorded_meeting_resets_the_count_of_its_series(users, configured, sent):
    uid = users()
    with app.app_context():
        connect(uid)
        start = NOW + timedelta(seconds=30)
        configured.events = [graph_event('occ', start, series='series-2')]
        db.session.add(CalendarSeries(user_id=uid, series_key='series-2', not_admitted_count=2))
        db.session.commit()
        sync(NOW)
        bot = db.session.get(MeetingBot, meeting(uid, 'occ').bot_id)
        bot.state, bot.ended_at = 'done', datetime.utcnow()
        db.session.commit()
        sync(NOW + timedelta(hours=2))
        assert meeting(uid, 'occ').state == 'recorded'
        assert CalendarSeries.query.filter_by(user_id=uid, series_key='series-2').one().not_admitted_count == 0


def test_a_refused_refresh_token_asks_the_user_to_connect_again(users, configured, sent, caplog):
    uid = users()
    configured.token_error = 'invalid_grant'
    with app.app_context():
        connection = connect(uid)
        connection.access_token_expires_at = NOW
        db.session.commit()
        sync(NOW)
        db.session.expire_all()
        connection = CalendarConnection.query.filter_by(user_id=uid).one()
        assert connection.status == 'reauth_required'
        assert connection.refresh_token is None and connection.access_token is None
        assert 'calendar.reauth_required' in [e.event for e in AuditEvent.query.filter_by(target_user_id=uid).all()]
        calls = len(configured.calls)
        sync(NOW + timedelta(minutes=1))
        assert len(configured.calls) == calls
    assert REFRESH not in caplog.text


def test_an_expired_access_token_is_renewed_and_rotated(users, configured, sent):
    uid = users()
    with app.app_context():
        connection = connect(uid)
        connection.access_token_expires_at = NOW + timedelta(minutes=2)
        connection.refresh_token = crypto.encrypt('old-refresh-token')
        db.session.commit()
        sync(NOW)
        db.session.expire_all()
        connection = CalendarConnection.query.filter_by(user_id=uid).one()
        assert crypto.decrypt(connection.refresh_token) == REFRESH
        refresh_call = [c for c in configured.calls if c['data'] and c['data'].get('grant_type') == 'refresh_token']
        assert refresh_call and refresh_call[0]['data']['refresh_token'] == 'old-refresh-token'


@pytest.mark.parametrize('answer', [None, 'invalid_grant'])
def test_a_renewal_reaches_only_the_connection_it_was_asked_for(users, configured, sent, monkeypatch, answer):
    """The calendar is disconnected while Microsoft answers, and another user
    gets the free row id: neither the tokens nor the refusal reach that row."""
    first, second = users(), users()
    configured.token_error = answer
    with app.app_context():
        theirs = crypto.encrypt('refresh-of-the-second')
    refresh = microsoft.GraphClient.refresh

    def slow(self, token):
        if token != 'refresh-of-the-first':
            return refresh(self, token)
        row = db.session.query(CalendarConnection.id).filter_by(user_id=first).scalar()
        CalendarConnection.query.filter_by(id=row).delete(synchronize_session=False)
        db.session.execute(CalendarConnection.__table__.insert().values(
            id=row, user_id=second, provider='microsoft', refresh_token=theirs, mode='all', status='connected',
            access_token_expires_at=NOW + timedelta(hours=1), created_at=NOW, updated_at=NOW))
        db.session.commit()
        return refresh(self, token)

    monkeypatch.setattr(microsoft.GraphClient, 'refresh', slow)
    with app.app_context():
        connection = connect(first)
        connection.access_token_expires_at = NOW
        connection.refresh_token = crypto.encrypt('refresh-of-the-first')
        db.session.commit()
        sync(NOW)
        db.session.expire_all()
        row = CalendarConnection.query.filter_by(user_id=second).one()
        assert (row.refresh_token, row.access_token, row.status) == (theirs, None, 'connected')


def test_a_user_without_the_permission_is_not_read(users, configured, sent):
    uid = users(allowed=False)
    configured.events = [graph_event('e1', NOW + timedelta(seconds=30))]
    with app.app_context():
        connect(uid)
        sync(NOW)
        assert configured.calls == [] and sent == []


@pytest.mark.parametrize('enabled', [True, False])
def test_old_meetings_are_removed(users, configured, sent, monkeypatch, enabled):
    monkeypatch.setattr(service, 'is_enabled', lambda: enabled)
    uid = users()
    with app.app_context():
        connect(uid, mode='off')
        db.session.add(CalendarMeeting(user_id=uid, event_id='old', series_key='old', start_at=NOW - timedelta(days=9),
                                       end_at=NOW - timedelta(days=8, hours=23), state='scheduled'))
        db.session.commit()
        sync(NOW)
        assert meeting(uid, 'old') is None
