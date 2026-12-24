"""Every path sees the same hot setting (src/utils/system_settings.py).

The write path is the admin save (POST /admin/settings). The read paths are
the admin list (GET /admin/settings), the browser configuration (GET
/api/config), API v1 (GET /api/v1/capabilities) and the runtime readers: the
module attributes (src.app.ENABLE_INTERNAL_SHARING), the service functions
(public_sharing_enabled, idle_timeout_minutes, registration_enabled) and the
ASR connectors. Each case saves or clears a value once and reads it on every
path; with no saved value, each path reads .env, and without .env the
declared default.

The cases are chosen where the copies used to disagree: '1' saved for a
switch (registration read it as off, every other reader as on), a switch
saved with the type string (read as a non-empty, so true, string), a blank
.env value (off for some readers, unset for others), and asr_timeout_seconds
(.env won over the saved value, unlike every other setting).

SHARED-DB: every test puts back the rows it touched and removes its users.
"""

import json
import uuid
from datetime import datetime, timedelta

import pytest

import src.app as app_module
from src.app import app, db
from src.models import SystemSetting, User
from src.utils import system_settings

app.config['WTF_CSRF_ENABLED'] = False
app.config['TESTING'] = True

TOUCHED = ('enable_attachments', 'max_attachment_size_mb', 'max_attachments_per_recording',
           'allowed_attachment_extensions',
           'enable_internal_sharing', 'enable_public_sharing', 'allow_registration',
           'registration_requires_approval',
           'session_idle_timeout_minutes', 'max_concurrent_uploads', 'user_search_scope',
           'asr_timeout_seconds', 'default_auto_summarization', 'llm_config_json', 'asr_config_json')


@pytest.fixture(autouse=True)
def rows():
    """Put every touched row back as it was; start each hot row unsaved."""
    with app.app_context():
        saved = {}
        for row in SystemSetting.query.filter(SystemSetting.key.in_(TOUCHED)).all():
            saved[row.key] = (row.value, row.setting_type, row.description, row.created_at, row.updated_at)
        for key in TOUCHED:
            if system_settings.is_hot(key):
                system_settings.save(key, None)
    yield
    with app.app_context():
        db.session.rollback()
        for key in TOUCHED:
            row = SystemSetting.query.filter_by(key=key).first()
            if key in saved:
                if row is None:
                    row = SystemSetting(key=key)
                    db.session.add(row)
                (row.value, row.setting_type, row.description,
                 row.created_at, row.updated_at) = saved[key]
            elif row is not None:
                db.session.delete(row)
        db.session.commit()


@pytest.fixture
def clean_env(monkeypatch):
    for key in TOUCHED:
        if system_settings.is_hot(key):
            s = system_settings.setting(key)
            for name in (s.env,) + s.env_aliases:
                monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _client(is_admin):
    with app.app_context():
        suffix = uuid.uuid4().hex[:8]
        user = User(username=f'hs_{suffix}', email=f'hs_{suffix}@local.test', password='x', is_admin=is_admin)
        db.session.add(user)
        db.session.commit()
        user_id = user.id
    client = app.test_client()
    with client.session_transaction() as s:
        s['_user_id'] = str(user_id)
        s['_fresh'] = True
    return client, user_id


@pytest.fixture
def admin():
    client, user_id = _client(True)
    yield client
    with app.app_context():
        db.session.delete(db.session.get(User, user_id))
        db.session.commit()


def _listed(client, key):
    return next(r for r in client.get('/admin/settings').get_json() if r['key'] == key)


def _config(client):
    response = client.get('/api/config')
    assert response.status_code == 200
    return response.get_json()


def _read(fn):
    """A runtime read in a fresh app context, as each request has its own."""
    with app.app_context():
        return fn()


def _save(client, key, value, setting_type=None):
    body = {'key': key, 'value': value}
    if setting_type:
        body['setting_type'] = setting_type
    return client.post('/admin/settings', json=body)


# --- a switch: admin save, admin list, /api/config, API v1, runtime ----------------

def _internal_sharing_everywhere(client):
    from src.services import recording_scope
    return {
        'admin': _listed(client, 'enable_internal_sharing')['value'],
        'config': _config(client)['enable_internal_sharing'],
        'api_v1': client.get('/api/v1/capabilities').get_json()['features']['internal_sharing'],
        'module': _read(lambda: app_module.ENABLE_INTERNAL_SHARING),
        'service': _read(recording_scope.sharing_enabled),
        'owner': _read(lambda: system_settings.get('enable_internal_sharing')),
    }


@pytest.mark.parametrize('raw, expected', [('true', True), ('1', True), ('yes', True), (True, True),
                                           ('false', False), ('0', False), (False, False)])
def test_a_saved_switch_reads_the_same_on_every_path(admin, clean_env, raw, expected):
    clean_env.setenv('ENABLE_INTERNAL_SHARING', 'false' if expected else 'true')
    assert _save(admin, 'enable_internal_sharing', raw).status_code == 200
    seen = _internal_sharing_everywhere(admin)
    assert seen == {'admin': 'true' if expected else 'false', 'config': expected, 'api_v1': expected,
                    'module': expected, 'service': expected, 'owner': expected}
    with app.app_context():
        # Stored as the readers parse it, with the declared type.
        row = SystemSetting.query.filter_by(key='enable_internal_sharing').first()
        assert (row.value, row.setting_type) == ('true' if expected else 'false', 'boolean')


@pytest.mark.parametrize('env, expected', [('true', True), ('false', False), (None, False)])
def test_the_env_value_applies_on_every_path_while_none_is_saved(admin, clean_env, env, expected):
    if env is not None:
        clean_env.setenv('ENABLE_INTERNAL_SHARING', env)
    seen = _internal_sharing_everywhere(admin)
    assert seen == {'admin': 'true' if expected else 'false', 'config': expected, 'api_v1': expected,
                    'module': expected, 'service': expected, 'owner': expected}
    assert _listed(admin, 'enable_internal_sharing')['source'] == 'env'


def test_clearing_a_saved_switch_returns_every_path_to_env(admin, clean_env):
    clean_env.setenv('ENABLE_INTERNAL_SHARING', 'true')
    assert _save(admin, 'enable_internal_sharing', 'false').status_code == 200
    assert set(_internal_sharing_everywhere(admin).values()) == {False, 'false'}
    assert _save(admin, 'enable_internal_sharing', '').status_code == 200
    assert set(_internal_sharing_everywhere(admin).values()) == {True, 'true'}


def test_attachment_defaults_and_positive_size_limit(admin, clean_env):
    config = _config(admin)
    # Off until an administrator turns them on
    assert config['enable_attachments'] is False and config['max_attachment_size_mb'] == 10
    assert _listed(admin, 'enable_attachments')['value'] == 'false'
    clean_env.setenv('ENABLE_ATTACHMENTS', 'true')
    assert _config(admin)['enable_attachments'] is True
    assert _listed(admin, 'max_attachment_size_mb')['value'] == '10'
    clean_env.setenv('MAX_ATTACHMENT_SIZE_MB', '0')
    assert _config(admin)['max_attachment_size_mb'] == 10
    clean_env.setenv('MAX_ATTACHMENT_SIZE_MB', '12')
    assert _config(admin)['max_attachment_size_mb'] == 12
    for bad in (0, -1, '1.5', True):
        assert _save(admin, 'max_attachment_size_mb', bad).status_code == 400
    assert _save(admin, 'max_attachment_size_mb', 7).status_code == 200
    assert _config(admin)['max_attachment_size_mb'] == 7
    assert _save(admin, 'enable_attachments', False).status_code == 200
    assert _config(admin)['enable_attachments'] is False
    assert _save(admin, 'enable_attachments', True).status_code == 200
    assert _config(admin)['enable_attachments'] is True


def test_attachment_extensions_are_a_list(admin, clean_env):
    assert _config(admin)['allowed_attachment_extensions'] == ''
    assert _listed(admin, 'allowed_attachment_extensions')['value'] == ''
    assert _save(admin, 'allowed_attachment_extensions', 'doc,  docx').status_code == 200
    assert _listed(admin, 'allowed_attachment_extensions')['value'] == 'doc,docx'
    assert _config(admin)['allowed_attachment_extensions'] == 'doc,docx'
    assert _read(lambda: system_settings.get('allowed_attachment_extensions')) == 'doc,docx'
    # Commas, semicolons and whitespace separate; empty pieces are ignored.
    for raw, stored in (('pdf docx', 'pdf,docx'), ('pdf; docx', 'pdf,docx'), ('.pdf, .docx,', 'pdf,docx'),
                        ('PDF\ntxt;;md', 'pdf,txt,md'), ('doc,  docx', 'doc,docx')):
        assert _save(admin, 'allowed_attachment_extensions', raw).status_code == 200, raw
        assert _listed(admin, 'allowed_attachment_extensions')['value'] == stored, raw
        assert _config(admin)['allowed_attachment_extensions'] == stored, raw
    # A saved list wins over an unreadable environment value.
    clean_env.setenv('ALLOWED_ATTACHMENT_EXTENSIONS', 'doc, ../bat')
    assert _config(admin)['allowed_attachment_extensions'] == 'doc,docx'
    bad = _save(admin, 'allowed_attachment_extensions', 'doc, docx; zip, ../bat *.pdf')
    assert bad.status_code == 400
    assert bad.json['code'] == 'invalid_attachment_extensions'
    assert bad.json['error'].startswith('These are not valid file extensions: ../bat, *.pdf. ')
    assert 'commas, spaces or semicolons' in bad.json['error']
    assert _config(admin)['allowed_attachment_extensions'] == 'doc,docx'
    for raw in ('tar.gz', '*.pdf', '../pdf', 'a' * 17, 'doc, .tar.gz', 'pdf, 文档'):
        refused = _save(admin, 'allowed_attachment_extensions', raw)
        assert refused.status_code == 400, raw
        assert refused.json['code'] == 'invalid_attachment_extensions', raw
        assert _config(admin)['allowed_attachment_extensions'] == 'doc,docx', raw
    assert _save(admin, 'allowed_attachment_extensions', '').status_code == 200
    # Clearing the saved value returns to the unreadable .env, which blocks
    # the client list instead of allowing every extension.
    assert _config(admin)['allowed_attachment_extensions'] is None
    listed = _listed(admin, 'allowed_attachment_extensions')
    assert listed['value'] == 'doc, ../bat' and listed['source'] == 'env'
    clean_env.setenv('ALLOWED_ATTACHMENT_EXTENSIONS', 'DOC, .txt')
    assert _config(admin)['allowed_attachment_extensions'] == 'doc,txt'
    assert _listed(admin, 'allowed_attachment_extensions')['value'] == 'doc,txt'
    clean_env.setenv('ALLOWED_ATTACHMENT_EXTENSIONS', 'DOC .txt;md,')
    assert _config(admin)['allowed_attachment_extensions'] == 'doc,txt,md'
    assert _listed(admin, 'allowed_attachment_extensions')['value'] == 'doc,txt,md'


def test_attachment_extensions_of_separators_only_allow_every_extension(admin, clean_env):
    """A value without an entry is empty: from .env it sets nothing, and
    saved it clears the saved list, so .env applies again."""
    clean_env.setenv('ALLOWED_ATTACHMENT_EXTENSIONS', ', ;')
    assert _config(admin)['allowed_attachment_extensions'] == ''
    listed = _listed(admin, 'allowed_attachment_extensions')
    assert listed['value'] == ''
    clean_env.setenv('ALLOWED_ATTACHMENT_EXTENSIONS', 'pdf')
    assert _save(admin, 'allowed_attachment_extensions', 'txt').status_code == 200
    assert _config(admin)['allowed_attachment_extensions'] == 'txt'
    assert _save(admin, 'allowed_attachment_extensions', ' ,; ').status_code == 200
    assert _config(admin)['allowed_attachment_extensions'] == 'pdf'
    assert _listed(admin, 'allowed_attachment_extensions')['source'] == 'env'


def test_invalid_attachment_extensions_message_is_translated(admin, clean_env):
    from src.utils import localization
    clean_env.setattr(localization, 'request_language', lambda: 'de')
    refused = _save(admin, 'allowed_attachment_extensions', '*.pdf')
    assert refused.status_code == 400 and refused.json['code'] == 'invalid_attachment_extensions'
    assert refused.json['error'].startswith('Diese Dateiendungen sind ungültig: *.pdf. ')
    assert 'Kommas, Leerzeichen oder Semikolons' in refused.json['error']


def test_file_count_limit_is_a_positive_whole_number(admin, clean_env):
    assert _config(admin)['max_attachments_per_recording'] == 20
    assert _listed(admin, 'max_attachments_per_recording')['value'] == '20'
    clean_env.setenv('MAX_ATTACHMENTS_PER_RECORDING', '0')
    assert _config(admin)['max_attachments_per_recording'] == 20
    clean_env.setenv('MAX_ATTACHMENTS_PER_RECORDING', '5')
    assert _config(admin)['max_attachments_per_recording'] == 5
    for bad in (0, -1, '1.5', True, ''):
        response = _save(admin, 'max_attachments_per_recording', bad)
        if bad == '':
            # An empty value clears the saved row: the .env value applies again
            assert response.status_code == 200
            continue
        assert response.status_code == 400, bad
        assert response.json['code'] == 'positive_integer_required', bad
    assert _save(admin, 'max_attachments_per_recording', 30).status_code == 200
    assert _config(admin)['max_attachments_per_recording'] == 30


def test_the_declared_type_wins_over_the_type_in_the_request(admin, clean_env):
    """Saved with setting_type 'string', 'false' was a non-empty string, so a
    reader that took bool() of it saw true."""
    from src.services.public_shares import public_sharing_enabled
    assert _save(admin, 'enable_public_sharing', 'false', setting_type='string').status_code == 200
    assert _listed(admin, 'enable_public_sharing')['setting_type'] == 'boolean'
    assert _read(public_sharing_enabled) is False
    assert _read(lambda: app_module.ENABLE_PUBLIC_SHARING) is False


def test_a_switch_refuses_a_word_it_cannot_read(admin, clean_env):
    response = _save(admin, 'enable_public_sharing', 'maybe')
    assert response.status_code == 400
    with app.app_context():
        assert SystemSetting.query.filter_by(key='enable_public_sharing').first().value is None


# --- registration: '1' saved, a blank .env value ------------------------------------

@pytest.mark.parametrize('raw', ['yes', '1'])
def test_the_same_words_are_on_saved_and_in_env(clean_env, raw):
    from src.api.auth import registration_enabled
    clean_env.setenv('ALLOW_REGISTRATION', raw)
    assert _read(registration_enabled) is True
    clean_env.setenv('ALLOW_REGISTRATION', 'false')
    with app.app_context():
        SystemSetting.set_setting('allow_registration', raw, None, 'boolean')
    assert _read(registration_enabled) is True


def test_registration_reads_a_saved_switch_like_every_other_reader(admin, clean_env):
    """registration_enabled read only 'true' as on; the rest read 1 and yes too."""
    from src.api.auth import registration_enabled
    clean_env.setenv('ALLOW_REGISTRATION', 'false')
    with app.app_context():
        # A row saved by an earlier version, which stored the text as sent.
        SystemSetting.set_setting('allow_registration', '1', None, 'boolean')
    assert _read(registration_enabled) is True
    assert _read(lambda: system_settings.get('allow_registration')) is True
    assert _listed(admin, 'allow_registration')['value'] == '1'


def test_registration_requires_approval_reads_env_default_and_a_saved_one(clean_env):
    """Unset, the declared default (off) applies; .env true turns it on, and a
    saved '1' reads as on like every other switch."""
    from src.api.auth import registration_requires_approval
    assert _read(registration_requires_approval) is False
    assert _read(lambda: system_settings.get('registration_requires_approval')) is False
    clean_env.setenv('REGISTRATION_REQUIRES_APPROVAL', 'true')
    assert _read(registration_requires_approval) is True
    assert _read(lambda: system_settings.get('registration_requires_approval')) is True
    clean_env.setenv('REGISTRATION_REQUIRES_APPROVAL', 'false')
    with app.app_context():
        # A row saved by an earlier version, which stored the text as sent.
        SystemSetting.set_setting('registration_requires_approval', '1', None, 'boolean')
    assert _read(registration_requires_approval) is True
    assert _read(lambda: system_settings.get('registration_requires_approval')) is True


def test_registration_requires_approval_admin_save_and_list_round_trip(admin, clean_env):
    from src.api.auth import registration_requires_approval
    clean_env.setenv('REGISTRATION_REQUIRES_APPROVAL', 'true')
    assert _save(admin, 'registration_requires_approval', False).status_code == 200
    assert _listed(admin, 'registration_requires_approval')['value'] == 'false'
    assert _read(registration_requires_approval) is False
    assert _save(admin, 'registration_requires_approval', True).status_code == 200
    assert _listed(admin, 'registration_requires_approval')['value'] == 'true'
    assert _read(registration_requires_approval) is True
    assert _read(lambda: system_settings.get('registration_requires_approval')) is True
    with app.app_context():
        row = SystemSetting.query.filter_by(key='registration_requires_approval').first()
        assert (row.value, row.setting_type) == ('true', 'boolean')
    assert _save(admin, 'registration_requires_approval', '').status_code == 200
    assert _listed(admin, 'registration_requires_approval')['value'] == 'true'
    assert _listed(admin, 'registration_requires_approval')['source'] == 'env'
    assert _read(registration_requires_approval) is True


@pytest.mark.parametrize('env, expected', [('', False), ('  ', False), ('true', True), (' TRUE ', True),
                                           ('1', True), ('yes', True), ('Yes', True),
                                           ('false', False), ('0', False), ('treu', False)])
def test_an_env_switch_reads_the_words_of_a_saved_one(clean_env, env, expected):
    """true, 1 and yes open registration, as saved; blank and any other value
    close it (#479); unset, the declared default applies."""
    from src.api.auth import registration_enabled
    clean_env.setenv('ALLOW_REGISTRATION', env)
    assert _read(registration_enabled) is expected
    assert system_settings.env_value('allow_registration') is expected


# --- an integer: admin save, admin list, /api/config, runtime ---------------------

def test_a_saved_integer_reads_the_same_on_every_path(admin, clean_env):
    from src.services.session_policy import idle_timeout_minutes
    clean_env.setenv('SESSION_IDLE_TIMEOUT_MINUTES', '45')
    clean_env.setenv('MAX_CONCURRENT_UPLOADS', '9')
    assert _read(idle_timeout_minutes) == 45 and _config(admin)['max_concurrent_uploads'] == 9

    assert _save(admin, 'session_idle_timeout_minutes', '15').status_code == 200
    assert _save(admin, 'max_concurrent_uploads', 4).status_code == 200
    assert _listed(admin, 'session_idle_timeout_minutes')['value'] == '15'
    assert _read(idle_timeout_minutes) == 15
    assert _config(admin)['max_concurrent_uploads'] == 4
    assert _read(lambda: system_settings.get('max_concurrent_uploads')) == 4


def test_an_integer_refuses_a_value_it_cannot_read(admin, clean_env):
    assert _save(admin, 'session_idle_timeout_minutes', 'ten').status_code == 400
    assert _save(admin, 'session_idle_timeout_minutes', True).status_code == 400


def test_an_unreadable_saved_integer_counts_as_unset(clean_env):
    from src.services.session_policy import idle_timeout_minutes
    clean_env.setenv('SESSION_IDLE_TIMEOUT_MINUTES', '30')
    with app.app_context():
        SystemSetting.set_setting('session_idle_timeout_minutes', 'soon', None, 'string')
    assert _read(idle_timeout_minutes) == 30


# --- a choice ------------------------------------------------------------------------

def test_a_choice_is_checked_on_save_and_on_read(admin, clean_env):
    from src.services import user_lookup
    assert _save(admin, 'user_search_scope', 'everybody').status_code == 400
    assert _save(admin, 'user_search_scope', 'Groups').status_code == 200
    assert _read(user_lookup.search_scope) == 'groups'
    assert _config(admin)['user_search_scope'] == 'groups'
    with app.app_context():
        # A row an earlier version stored without the check.
        SystemSetting.set_setting('user_search_scope', 'nobody', None, 'string')
    clean_env.setenv('USER_SEARCH_SCOPE', 'exact')
    assert _read(user_lookup.search_scope) == 'exact'
    assert _config(admin)['user_search_scope'] == 'exact'


# --- secrets -------------------------------------------------------------------------

def test_secret_values_are_never_returned(admin, clean_env):
    marker = f'sk-hot-settings-{uuid.uuid4().hex}'
    with app.app_context():
        for key in system_settings.SECRET_KEYS:
            row = SystemSetting.query.filter_by(key=key).first()
            if row is None:
                row = SystemSetting(key=key, setting_type='string')
                db.session.add(row)
            row.value = json.dumps({'models': [], 'api_key': marker})
        db.session.commit()
    user, user_id = _client(False)
    try:
        for client in (admin, user):
            for path in ('/admin/settings', '/api/config', '/api/v1/capabilities'):
                response = client.get(path)
                assert marker not in response.get_data(as_text=True), path
        listed = {r['key'] for r in admin.get('/admin/settings').get_json()}
        assert not listed & system_settings.SECRET_KEYS
        for key in system_settings.SECRET_KEYS:
            response = _save(admin, key, marker)
            assert response.status_code == 400 and marker not in response.get_data(as_text=True)
    finally:
        with app.app_context():
            db.session.delete(db.session.get(User, user_id))
            db.session.commit()


def test_no_secret_setting_is_exposed_or_listed():
    with app.app_context():
        exposed = system_settings.exposed_values()
    for s in system_settings.SETTINGS:
        if s.secret:
            assert s.key not in exposed and not system_settings.admin_listed(s.key), s.key
    assert set(exposed) == {s.key for s in system_settings.SETTINGS if s.exposed}


# --- asr_timeout_seconds: a saved value wins over ASR_TIMEOUT ---------------------

class _Connector:
    """The timeout rule of every ASR connector, on a connector without a server."""

    def __init__(self, cls, config_timeout):
        self.connector = cls.__new__(cls)
        self.connector._config_timeout = config_timeout


def _connector_timeouts(config_timeout=1200):
    from src.services.transcription.connectors.alibaba_funasr import AlibabaFunASRConnector
    from src.services.transcription.connectors.asr_endpoint import ASREndpointConnector
    from src.services.transcription.connectors.audiocpp import AudioCppTranscriptionConnector
    from src.services.transcription.connectors.openasr import OpenASRTranscriptionConnector
    classes = (ASREndpointConnector, AlibabaFunASRConnector, OpenASRTranscriptionConnector,
               AudioCppTranscriptionConnector)
    with app.app_context():
        return {_Connector(cls, config_timeout).connector.timeout for cls in classes}


def test_every_asr_connector_reads_the_timeout_the_same_way(admin, clean_env):
    # Nothing saved, no .env: the connector's own timeout.
    assert _connector_timeouts(1200) == {1200}
    clean_env.setenv('ASR_TIMEOUT', '2400')
    assert _connector_timeouts(1200) == {2400}
    # The legacy variable name still counts.
    clean_env.delenv('ASR_TIMEOUT')
    clean_env.setenv('asr_timeout_seconds', '2500')
    assert _connector_timeouts(1200) == {2500}
    clean_env.setenv('ASR_TIMEOUT', '2400')
    # A saved value wins over .env, as for every other hot setting.
    assert _save(admin, 'asr_timeout_seconds', '3600').status_code == 200
    assert _connector_timeouts(1200) == {3600}
    assert _listed(admin, 'asr_timeout_seconds')['value'] == '3600'
    assert _save(admin, 'asr_timeout_seconds', '').status_code == 200
    assert _connector_timeouts(1200) == {2400}
    assert _listed(admin, 'asr_timeout_seconds')['source'] == 'env'


def test_the_registry_gives_connectors_the_env_timeout(clean_env):
    from src.services.transcription.registry import ConnectorRegistry
    assert ConnectorRegistry._env_asr_timeout() == 1800
    clean_env.setenv('ASR_TIMEOUT', 'soon')
    assert ConnectorRegistry._env_asr_timeout() == 1800
    clean_env.setenv('ASR_TIMEOUT', '900')
    assert ConnectorRegistry._env_asr_timeout() == 900


@pytest.mark.parametrize('value, age, cleared', [
    ('1800', timedelta(0), True),            # the value the first start saved
    ('1800', timedelta(days=3), False),      # saved by an administrator since
    ('2400', timedelta(0), False),           # another value
])
def test_the_seeded_asr_timeout_is_cleared_once(clean_env, value, age, cleared):
    with app.app_context():
        row = SystemSetting.query.filter_by(key='asr_timeout_seconds').first()
        if row is None:
            row = SystemSetting(key='asr_timeout_seconds', setting_type='integer')
            db.session.add(row)
        now = datetime.utcnow()
        row.value, row.created_at, row.updated_at = value, now - age, now
        db.session.commit()
        system_settings.clear_seeded_values()
        row = SystemSetting.query.filter_by(key='asr_timeout_seconds').first()
        assert (row.value is None) is cleared
        clean_env.setenv('ASR_TIMEOUT', '3000')
    expected = 3000 if cleared else int(value)
    assert _read(lambda: system_settings.get('asr_timeout_seconds')) == expected


# --- user defaults read .env like every other hot setting ---------------------------

@pytest.mark.parametrize('env, expected', [('true', 'true'), ('false', 'false'), ('1', 'true'),
                                           ('YES', 'true'), ('', 'false'), ('off', 'false'), (None, 'true')])
def test_a_user_default_switch_reads_env_like_the_owner(clean_env, env, expected):
    from src.services import user_defaults
    clean_env.delenv('DEFAULT_AUTO_SUMMARIZATION', raising=False)
    if env is not None:
        clean_env.setenv('DEFAULT_AUTO_SUMMARIZATION', env)
    default = user_defaults.get('default_auto_summarization')
    with app.app_context():
        system_settings.save('default_auto_summarization', None)
        assert default.fallback() == expected == default.current()
        assert system_settings.as_text('default_auto_summarization',
                                       system_settings.get('default_auto_summarization')) == expected
