"""The resolver guarantees that a regression would quietly undo.

A role dedicated its own server keeps its own Extra Body and never borrows the
text one, the text key travels only to the text server, environment base URLs
lose their trailing comment, an assignment is validated instead of reverted,
and an assignment made in System Settings reaches the next request's
availability gate and its token row without a restart.
"""

import json
import os
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import SystemSetting, User
from src.services import llm, llm_config

app.config['WTF_CSRF_ENABLED'] = False

ENV_NAMES = (
    'TEXT_MODEL_API_KEY', 'TEXT_MODEL_BASE_URL', 'TEXT_MODEL_NAME', 'TEXT_MODEL_EXTRA_BODY',
    'CHAT_MODEL_API_KEY', 'CHAT_MODEL_BASE_URL', 'CHAT_MODEL_NAME', 'CHAT_MODEL_EXTRA_BODY',
    'TRANSLATION_MODEL_API_KEY', 'TRANSLATION_MODEL_BASE_URL', 'TRANSLATION_MODEL_NAME',
    'TRANSLATION_MODEL_EXTRA_BODY',
    'GPT5_FORCE_MODE', 'GPT5_REASONING_EFFORT', 'GPT5_VERBOSITY',
    'CHAT_GPT5_FORCE_MODE', 'CHAT_GPT5_REASONING_EFFORT', 'CHAT_GPT5_VERBOSITY',
    'TRANSLATION_GPT5_FORCE_MODE', 'TRANSLATION_GPT5_REASONING_EFFORT',
    'TRANSLATION_GPT5_VERBOSITY',
)


@pytest.fixture
def ctx():
    with app.app_context():
        _clear_document()
        yield
        db.session.rollback()
        _clear_document()


@pytest.fixture
def clean_env(monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _clear_document():
    SystemSetting.query.filter_by(key=llm_config.SETTING_KEY).delete()
    db.session.commit()
    llm_config.clear_client_cache()


def _write_document(document):
    SystemSetting.set_setting(llm_config.SETTING_KEY, json.dumps(document))
    db.session.commit()
    llm_config.clear_client_cache()


def _text_env(monkeypatch):
    monkeypatch.setenv('TEXT_MODEL_API_KEY', 'text-key')
    monkeypatch.setenv('TEXT_MODEL_BASE_URL', 'http://text.lan/v1')
    monkeypatch.setenv('TEXT_MODEL_NAME', 'text-model')


def _login_client(user):
    client = app.test_client()
    with client.session_transaction() as session:
        session['_user_id'] = str(user.id)
        session['_fresh'] = True
    return client


@pytest.fixture
def admin_client(ctx):
    with app.app_context():
        suffix = uuid.uuid4().hex[:8]
        admin = User(username=f'llmreg_{suffix}', email=f'llmreg_{suffix}@local.test',
                     password='x', is_admin=True)
        db.session.add(admin)
        db.session.commit()
        admin_id = admin.id
    try:
        yield _login_client(SimpleNamespace(id=admin_id))
    finally:
        with app.app_context():
            db.session.delete(db.session.get(User, admin_id))
            db.session.commit()


# ---------------------------------------------------------------- environment


def test_an_environment_base_url_loses_a_trailing_comment(clean_env):
    """``TEXT_MODEL_BASE_URL=http://host/v1#note`` still means ``http://host/v1``."""
    clean_env.setenv('TEXT_MODEL_BASE_URL', 'http://text.lan/v1#local server')
    clean_env.setenv('TEXT_MODEL_NAME', 'text-model')
    clean_env.setenv('CHAT_MODEL_BASE_URL', 'http://chat.lan/v1#cheap')
    clean_env.setenv('CHAT_MODEL_NAME', 'chat-model')
    clean_env.setenv('TRANSLATION_MODEL_BASE_URL', 'http://tr.lan/v1#fast')
    clean_env.setenv('TRANSLATION_MODEL_NAME', 'tr-model')

    assert llm_config.resolve_config('text')['base_url'] == 'http://text.lan/v1'
    assert llm_config.resolve_config('chat')['base_url'] == 'http://chat.lan/v1'
    assert llm_config.resolve_config('translation')['base_url'] == 'http://tr.lan/v1'


def test_a_dedicated_role_does_not_inherit_the_text_extra_body(ctx, clean_env):
    _text_env(clean_env)
    clean_env.setenv('TEXT_MODEL_EXTRA_BODY', '{"reasoning_effort": "low"}')
    clean_env.setenv('CHAT_MODEL_BASE_URL', 'http://chat.lan/v1')
    clean_env.setenv('CHAT_MODEL_NAME', 'chat-model')

    text = llm_config.resolve_config('text')
    chat = llm_config.resolve_config('chat')

    assert text['extra_body'] == {'reasoning_effort': 'low'}
    assert chat['base_url'] == 'http://chat.lan/v1'
    assert chat['extra_body'] == {}
    assert chat['extra_body_error'] is None


def test_a_dedicated_role_keeps_only_its_own_extra_body(ctx, clean_env):
    _text_env(clean_env)
    clean_env.setenv('TEXT_MODEL_EXTRA_BODY', '{"reasoning_effort": "low"}')
    clean_env.setenv('CHAT_MODEL_BASE_URL', 'http://chat.lan/v1')
    clean_env.setenv('CHAT_MODEL_NAME', 'chat-model')
    clean_env.setenv('CHAT_MODEL_EXTRA_BODY',
                     '{"chat_template_kwargs": {"enable_thinking": false}}')

    chat = llm_config.resolve_config('chat')

    assert chat['extra_body'] == {'chat_template_kwargs': {'enable_thinking': False}}
    assert chat['extra_body_error'] is None


def test_a_role_without_its_own_configuration_inherits_text(ctx, clean_env):
    _text_env(clean_env)
    clean_env.setenv('TEXT_MODEL_EXTRA_BODY', '{"reasoning_effort": "low"}')

    chat = llm_config.resolve_config('chat', reveal_key=True)

    assert chat['uses_text_model'] is True
    assert chat['model_name'] == 'text-model'
    assert chat['base_url'] == 'http://text.lan/v1'
    assert chat['api_key'] == 'text-key'
    assert chat['extra_body'] == {'reasoning_effort': 'low'}


def test_the_text_key_reaches_only_the_text_server(ctx, clean_env):
    _text_env(clean_env)
    clean_env.setenv('CHAT_MODEL_BASE_URL', 'http://chat.lan/v1')
    clean_env.setenv('CHAT_MODEL_NAME', 'chat-model')
    clean_env.setenv('TRANSLATION_MODEL_NAME', 'tr-model')

    chat = llm_config.resolve_config('chat', reveal_key=True)
    translation = llm_config.resolve_config('translation', reveal_key=True)

    assert chat['api_key'] is None
    assert translation['base_url'] == 'http://text.lan/v1'
    assert translation['api_key'] == 'text-key'


# ---------------------------------------------------------------- assignments


@pytest.mark.parametrize('model_id', [5, True, '', '   '])
def test_an_assignment_that_is_not_a_model_id_is_rejected(admin_client, model_id):
    """A bad body is a 400, not a role silently reverted to the environment."""
    response = admin_client.post('/admin/llm-config/assignments/text',
                                 json={'model_id': model_id})

    assert response.status_code == 400
    assert response.get_json()['code'] == 'llm_invalid_model_id'
    assert set(llm_config.load_document()['assignments'].values()) == {None}


def _assigned_text_model():
    model = llm_config.create_model({
        'label': 'Text model', 'base_url': 'http://text.lan/v1', 'model_name': 'text-model',
    }).model
    llm_config.assign_model('text', model['id'])
    db.session.commit()
    return model['id']


@pytest.mark.parametrize('kwargs,status,code', [
    ({'data': '{"model_id": ', 'content_type': 'application/json'}, 400, 'invalid_json'),
    ({'data': 'model_id=', 'content_type': 'application/x-www-form-urlencoded'}, 415, 'invalid_json'),
    ({'json': [None]}, 400, 'body_must_be_object'),
    ({'json': {}}, 400, 'missing_required_field'),
    ({}, 400, 'no_data_provided'),
])
def test_a_malformed_assignment_body_keeps_the_role(admin_client, kwargs, status, code):
    """A body that cannot be read is refused; it never reads as model_id null (#661)."""
    model_id = _assigned_text_model()

    response = admin_client.post('/admin/llm-config/assignments/text', **kwargs)

    assert response.status_code == status
    assert response.get_json()['code'] == code
    db.session.expire_all()
    assert llm_config.load_document()['assignments']['text'] == model_id


@pytest.mark.parametrize('url', ['/admin/llm-config/models', '/admin/llm-config/test'])
def test_a_malformed_model_body_is_refused(admin_client, url):
    response = admin_client.post(url, data='{"label": ', content_type='application/json')

    assert response.status_code == 400
    assert response.get_json()['code'] == 'invalid_json'


def test_an_assignment_to_an_unknown_model_is_not_found(admin_client):
    response = admin_client.post('/admin/llm-config/assignments/text',
                                 json={'model_id': 'm_doesnotexist'})

    assert response.status_code == 404
    assert response.get_json()['code'] == 'llm_model_not_found'
    assert set(llm_config.load_document()['assignments'].values()) == {None}


def test_an_assignment_to_a_deleted_model_reads_as_unassigned(admin_client):
    """The API answers with what the resolver does, so the UI selects 'Environment'."""
    _write_document({'models': [], 'assignments': {'chat': 'm_deleted'}})

    data = admin_client.get('/admin/llm-config').get_json()

    assert data['assignments'].get('chat') is None
    assert data['roles']['chat']['source'] == 'environment'


# ---------------------------------------------------------------- hot apply


def _answer(content):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content),
                                 finish_reason='stop')],
        usage=None,
    )


def _stream_events():
    return iter([
        'data: ' + json.dumps({'delta': 'pong'}) + '\n\n',
        'data: ' + json.dumps({'end_of_stream': True}) + '\n\n',
    ])


class _RecordingOpenAI:
    """An OpenAI client that answers DIRECT, then streams 'pong' with usage."""

    calls = []

    def __init__(self, api_key=None, base_url=None, **_):
        self.base_url = base_url
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        _RecordingOpenAI.calls.append((self.base_url, kwargs['model'], kwargs.get('stream')))
        if not kwargs.get('stream'):
            return _answer('DIRECT')
        usage = SimpleNamespace(prompt_tokens=3, completion_tokens=1, total_tokens=4)
        return iter([
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content='pong'),
                                                     finish_reason=None)], usage=None),
            SimpleNamespace(choices=[], usage=usage),
        ])


def test_inquire_runs_on_a_chat_model_alone(ctx, clean_env, admin_client, monkeypatch):
    """Without a text model, the gate and every Inquire request use the chat
    model assigned after import, and the usage is recorded under its name (#661)."""
    with patch('src.api.inquire.ENABLE_INQUIRE_MODE', True):
        refused = admin_client.post('/api/inquire/chat', json={'message': 'hi'})
    assert refused.status_code == 503

    model = llm_config.create_model({
        'label': 'Chat model',
        'base_url': 'http://chat.lan/v1',
        'model_name': 'chat-model',
        'api_key': 'chat-key',
    }).model
    llm_config.assign_model('chat', model['id'])
    db.session.commit()
    assert not llm_config.is_configured('text')

    _RecordingOpenAI.calls = []
    monkeypatch.setattr(llm_config, 'OpenAI', _RecordingOpenAI)
    with patch('src.api.inquire.ENABLE_INQUIRE_MODE', True), \
         patch('src.services.token_tracking.token_tracker.record_usage') as usage:
        response = admin_client.post('/api/inquire/chat', json={'message': 'hi'})
        body = response.get_data(as_text=True)

    assert response.status_code == 200
    assert 'pong' in body
    # The router and the direct answer, both on the chat server and model.
    assert _RecordingOpenAI.calls == [('http://chat.lan/v1', 'chat-model', False),
                                      ('http://chat.lan/v1', 'chat-model', True)]
    assert [c.kwargs['model_name'] for c in usage.call_args_list] == ['chat-model']


# ---------------------------------------------------------------- completion adapter


COMPLETION_KEYS = {
    'api_key', 'base_url', 'model_name', 'gpt5_reasoning_effort', 'gpt5_verbosity',
    'gpt5_force', 'extra_body', 'extra_body_variable', 'extra_body_error',
}
COMPLETION_ADAPTERS = {
    'chat': llm.get_chat_config,
    'translation': llm.get_translation_config,
}


def _assigned_text_profile(**overrides):
    values = {
        'label': 'Text profile',
        'base_url': 'http://profile-text.lan/v1',
        'model_name': 'profile-text',
        'api_key': 'profile-key',
        'gpt5_force': True,
        'gpt5_reasoning_effort': 'high',
        'gpt5_verbosity': 'low',
    }
    values.update(overrides)
    model = llm_config.create_model(values).model
    llm_config.assign_model('text', model['id'])
    db.session.commit()
    return model


class _KeyRecordingOpenAI:
    """An OpenAI client that records the server, the key and the model of each request."""

    requests = []

    def __init__(self, api_key=None, base_url=None, **_):
        self.api_key = api_key
        self.base_url = base_url
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        _KeyRecordingOpenAI.requests.append((self.base_url, self.api_key, kwargs['model']))
        return _answer('ok')


COMPLETION_CALLS = {
    'chat': llm.call_chat_completion,
    'translation': llm.call_translation_completion,
}
DEDICATED_ROLES = [('chat', 'CHAT'), ('translation', 'TRANSLATION')]


def _recorded_requests(monkeypatch):
    """Every client built from here on records its requests in the returned list."""
    _KeyRecordingOpenAI.requests = []
    monkeypatch.setattr(llm_config, 'OpenAI', _KeyRecordingOpenAI)
    llm_config.clear_client_cache()
    return _KeyRecordingOpenAI.requests


def _send(call):
    call([{'role': 'user', 'content': 'hi'}])


@pytest.mark.parametrize('role, prefix', DEDICATED_ROLES)
def test_a_dedicated_environment_role_falls_back_to_the_text_environment(
        ctx, clean_env, role, prefix):
    """A dedicated role that omits its base URL or GPT-5 options uses
    TEXT_MODEL_BASE_URL and GPT5_* of the environment, as the admin guide
    documents, also when a text profile is assigned."""
    _text_env(clean_env)
    clean_env.setenv('GPT5_REASONING_EFFORT', 'minimal')
    clean_env.setenv('GPT5_VERBOSITY', 'minimal')
    _assigned_text_profile()
    clean_env.setenv(f'{prefix}_MODEL_NAME', f'{role}-model')
    clean_env.setenv(f'{prefix}_MODEL_API_KEY', f'{role}-key')

    resolved = llm_config.resolve_config(role, reveal_key=True)
    adapter = COMPLETION_ADAPTERS[role]()
    for config in (resolved, adapter):
        assert config['model_name'] == f'{role}-model'
        assert config['base_url'] == 'http://text.lan/v1'
        assert config['api_key'] == f'{role}-key'
        assert config['gpt5_reasoning_effort'] == 'minimal'
        assert config['gpt5_verbosity'] == 'minimal'
        # A dedicated role does not inherit GPT5_FORCE_MODE from text.
        assert config['gpt5_force'] is False
    assert set(adapter) == COMPLETION_KEYS
    # The text role itself uses the assigned profile.
    assert llm_config.resolve_config('text')['base_url'] == 'http://profile-text.lan/v1'


@pytest.mark.parametrize('role, prefix', DEDICATED_ROLES)
def test_a_dedicated_role_key_is_sent_to_the_text_environment_server_not_to_the_profile(
        ctx, clean_env, role, prefix):
    """With a text profile assigned, a role with a name and a key but no base
    URL still sends its requests to TEXT_MODEL_BASE_URL. The role's key never
    reaches the server of the profile."""
    _text_env(clean_env)
    _assigned_text_profile()
    clean_env.setenv(f'{prefix}_MODEL_NAME', f'{role}-model')
    clean_env.setenv(f'{prefix}_MODEL_API_KEY', f'{role}-key')
    requests = _recorded_requests(clean_env)

    _send(COMPLETION_CALLS[role])
    _send(llm.call_llm_completion)

    assert requests == [
        ('http://text.lan/v1', f'{role}-key', f'{role}-model'),
        ('http://profile-text.lan/v1', 'profile-key', 'profile-text'),
    ]


@pytest.mark.parametrize('role, prefix', DEDICATED_ROLES)
def test_a_dedicated_environment_role_on_the_text_profile_server_does_not_use_its_key(
        ctx, clean_env, role, prefix):
    """The key of an assigned text profile is never sent for a role that the
    environment configures, even when the role names the profile's server."""
    _text_env(clean_env)
    _assigned_text_profile()
    clean_env.setenv(f'{prefix}_MODEL_NAME', f'{role}-model')
    clean_env.setenv(f'{prefix}_MODEL_BASE_URL', 'http://profile-text.lan/v1')

    resolved = llm_config.resolve_config(role, reveal_key=True)
    adapter = COMPLETION_ADAPTERS[role]()
    requests = _recorded_requests(clean_env)
    _send(COMPLETION_CALLS[role])

    assert resolved['api_key'] is None
    assert adapter['api_key'] is None
    assert [(url, model) for url, _, model in requests] == [
        ('http://profile-text.lan/v1', f'{role}-model')]
    assert requests[0][1] not in ('profile-key', 'text-key')


@pytest.mark.parametrize('text_profile', [False, True])
@pytest.mark.parametrize('role, prefix', DEDICATED_ROLES)
def test_a_dedicated_environment_role_on_the_text_environment_server_uses_the_text_key(
        ctx, clean_env, role, prefix, text_profile):
    """A role whose base URL equals TEXT_MODEL_BASE_URL and that has no key of
    its own sends TEXT_MODEL_API_KEY, with or without an assigned text profile."""
    _text_env(clean_env)
    if text_profile:
        _assigned_text_profile()
    clean_env.setenv(f'{prefix}_MODEL_NAME', f'{role}-model')
    clean_env.setenv(f'{prefix}_MODEL_BASE_URL', 'http://text.lan/v1')

    resolved = llm_config.resolve_config(role, reveal_key=True)
    adapter = COMPLETION_ADAPTERS[role]()
    requests = _recorded_requests(clean_env)
    _send(COMPLETION_CALLS[role])

    assert resolved['api_key'] == 'text-key'
    assert adapter['api_key'] == 'text-key'
    assert requests == [('http://text.lan/v1', 'text-key', f'{role}-model')]


def test_the_completion_adapter_projects_a_profile_and_keeps_keys_apart(ctx, clean_env):
    _text_env(clean_env)
    profile = llm_config.create_model({
        'label': 'Chat profile',
        'base_url': 'http://chat-profile.lan/v1',
        'model_name': 'chat-profile',
        'api_key': 'secret-chat-key',
        'extra_body': {'reasoning': {'effort': 'low'}},
        'gpt5_force': True,
        'gpt5_reasoning_effort': 'high',
        'gpt5_verbosity': 'low',
    }).model
    llm_config.assign_model('chat', profile['id'])
    db.session.commit()

    resolved = llm_config.resolve_config('chat')
    adapter = llm.get_chat_config()

    assert resolved['api_key'] == llm_config.MASKED_API_KEY
    assert set(adapter) == COMPLETION_KEYS
    assert adapter == {
        'api_key': 'secret-chat-key',
        'base_url': 'http://chat-profile.lan/v1',
        'model_name': 'chat-profile',
        'gpt5_reasoning_effort': 'high',
        'gpt5_verbosity': 'low',
        'gpt5_force': True,
        'extra_body': {'reasoning': {'effort': 'low'}},
        'extra_body_variable': 'CHAT_MODEL_EXTRA_BODY',
        'extra_body_error': None,
    }


def test_an_inheriting_translation_adapter_uses_the_text_profile_and_extra_body(ctx, clean_env):
    _text_env(clean_env)
    _assigned_text_profile(extra_body={'reasoning_effort': 'low'})

    adapter = llm.get_translation_config()

    assert set(adapter) == COMPLETION_KEYS
    assert adapter['model_name'] == 'profile-text'
    assert adapter['base_url'] == 'http://profile-text.lan/v1'
    assert adapter['api_key'] == 'profile-key'
    assert adapter['gpt5_force'] is True
    assert adapter['gpt5_reasoning_effort'] == 'high'
    assert adapter['gpt5_verbosity'] == 'low'
    assert adapter['extra_body'] == {'reasoning_effort': 'low'}
    assert adapter['extra_body_variable'] == 'TEXT_MODEL_EXTRA_BODY'


def test_explicit_module_attributes_override_the_adapter_only(ctx, clean_env):
    _text_env(clean_env)
    clean_env.setenv('CHAT_MODEL_NAME', 'env-chat')
    clean_env.setenv('CHAT_MODEL_BASE_URL', 'http://env-chat.lan/v1')
    clean_env.setattr(llm, 'CHAT_MODEL_NAME', 'override-chat')
    clean_env.setattr(llm, 'CHAT_MODEL_BASE_URL', 'http://override-chat.lan/v1')
    clean_env.setattr(llm, 'CHAT_MODEL_EXTRA_BODY', {'override': True})

    adapter = llm.get_chat_config()

    assert adapter['model_name'] == 'override-chat'
    assert adapter['base_url'] == 'http://override-chat.lan/v1'
    assert adapter['extra_body'] == {'override': True}
    assert adapter['extra_body_variable'] == 'CHAT_MODEL_EXTRA_BODY'
    assert llm_config.resolve_config('chat')['model_name'] == 'env-chat'
