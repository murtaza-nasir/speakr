"""Secrets from a mounted file: NAME, else the first value line of NAME_FILE.

src/utils/secret_env.py holds the rule and the list of secrets that have the
file form. These tests cover the rule itself, one read path per secret (the
value of a file reaches the consumer), the masking of a file value in the
admin API, the start with a file that gives no secret (a logged
configuration error and the usual exit, no traceback), and a file that
becomes unreadable while the app runs (a warning, and the result of an unset
secret).

SHARED-DB: the two users, the admin of the bootstrap script and the ASR and
LLM settings are removed afterwards.
"""

import json
import logging
import os
import shutil
import subprocess
import sys
import uuid

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.app import app, db
from src.models import SystemSetting, User
from src.services import asr_config as ac
from src.services import llm_config
from src.services.transcription.exceptions import ConfigurationError
from src.services.transcription.registry import get_registry
from src.utils import secret_env
from src.utils.secret_env import SECRET_NAMES, SecretFileError, file_variable, secret_from_env

from tests.support import LoginClient as _Client

app.config['WTF_CSRF_ENABLED'] = False

NAME = 'SMTP_PASSWORD'
FILE = 'SMTP_PASSWORD_FILE'

ASR_ENV = (
    'TRANSCRIPTION_CONNECTOR', 'TRANSCRIPTION_BASE_URL', 'TRANSCRIPTION_API_KEY',
    'TRANSCRIPTION_MODEL', 'ASR_BASE_URL', 'ASR_API_KEY', 'ASR_DIARIZE', 'USE_ASR_ENDPOINT',
    'WHISPER_MODEL', 'TENCENT_SECRET_ID', 'TENCENT_SECRET_KEY',
)


@pytest.fixture
def env(monkeypatch):
    """No secret and no secret file in the environment, and a fresh warning memory."""
    for name in SECRET_NAMES:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(file_variable(name), raising=False)
    secret_env._reported.clear()
    yield monkeypatch
    secret_env._reported.clear()


@pytest.fixture
def asr_env(env):
    """The environment of an OpenAI Whisper connector without a key; the registry is reset."""
    for name in ASR_ENV:
        env.delenv(name, raising=False)
    env.setenv('TRANSCRIPTION_CONNECTOR', 'openai_whisper')
    env.setenv('TRANSCRIPTION_BASE_URL', 'http://env.lan/v1')
    env.setenv('TRANSCRIPTION_MODEL', 'whisper-1')
    registry = get_registry()
    registry._active_connector = None
    registry._connector_name = ''
    yield env
    # The next test builds its connector from its own environment.
    registry._active_connector = None
    registry._connector_name = ''


@pytest.fixture
def ctx():
    with app.app_context():
        yield
        SystemSetting.query.filter(
            SystemSetting.key.in_((ac.SETTING_KEY, llm_config.SETTING_KEY))).delete(
                synchronize_session=False)
        db.session.commit()
        llm_config.clear_client_cache()


@pytest.fixture
def admin_client():
    with app.app_context():
        suffix = uuid.uuid4().hex[:8]
        admin = User(username=f'sec_{suffix}', email=f'sec_{suffix}@local.test', password='x', is_admin=True)
        db.session.add(admin)
        db.session.commit()
        client = _Client(app, app.response_class)
        with client.session_transaction() as session:
            session['_user_id'] = str(admin.id)
            session['_fresh'] = True
        yield client
        SystemSetting.query.filter(
            SystemSetting.key.in_((ac.SETTING_KEY, llm_config.SETTING_KEY))).delete(
                synchronize_session=False)
        db.session.delete(db.session.get(User, admin.id))
        db.session.commit()
        llm_config.clear_client_cache()


def _write(tmp_path, content, name='secret-file'):
    path = tmp_path / name
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding='utf-8')
    return str(path)


# ----------------------------------------------------------------- the rule


def test_the_variable_wins_over_the_file(env, tmp_path):
    env.setenv(FILE, _write(tmp_path, 'file-value\n'))
    env.setenv(NAME, 'env-value')
    assert secret_from_env(NAME) == 'env-value'
    # Also when the file does not exist: it is not opened at all.
    env.setenv(FILE, str(tmp_path / 'missing'))
    assert secret_from_env(NAME, strict=True) == 'env-value'
    assert secret_env.secret_file_errors() == []


@pytest.mark.parametrize('direct', [None, '', '   '])
def test_the_file_is_used_when_the_variable_is_unset_or_blank(env, tmp_path, direct):
    if direct is not None:
        env.setenv(NAME, direct)
    env.setenv(FILE, _write(tmp_path, 'file-value\n'))
    assert secret_from_env(NAME) == 'file-value'


def test_an_explicit_value_is_returned_unchanged(env):
    env.setenv(NAME, '  spaced value ')
    assert secret_from_env(NAME) == '  spaced value '


def test_without_variable_and_file_the_default_is_returned(env):
    assert secret_from_env(NAME) == ''
    assert secret_from_env(NAME, None) is None
    env.setenv(FILE, '')
    assert secret_from_env(NAME, None, strict=True) is None
    # A variable that is set and empty is the empty value, as os.environ.get gives it.
    env.setenv(NAME, '')
    assert secret_from_env(NAME, None) == ''


def test_the_first_line_that_is_not_blank_or_a_comment_is_the_secret(env, tmp_path):
    env.setenv(FILE, _write(tmp_path, '\n   \n# a note\n  # another\n\t first-value \r\nsecond-value\n'))
    assert secret_from_env(NAME) == 'first-value'


def test_a_byte_order_mark_is_not_part_of_the_secret(env, tmp_path):
    env.setenv(FILE, _write(tmp_path, b'\xef\xbb\xbffile-value\n'))
    value = secret_from_env(NAME, strict=True)
    assert value == 'file-value'
    assert not value.startswith('﻿')
    # The mark also does not hide a comment on the first line.
    env.setenv(FILE, _write(tmp_path, b'\xef\xbb\xbf# note\nfile-value\n', 'second'))
    assert secret_from_env(NAME, strict=True) == 'file-value'


BAD_FILES = [None, b'', b'\n  \n', b'\n# only a note\n', b'private-value\xff\n', 'directory']


@pytest.mark.parametrize('content', BAD_FILES)
def test_a_file_without_a_secret_names_the_variable_only(env, tmp_path, content):
    path = tmp_path / 'private-path'
    if content == 'directory':
        path.mkdir()
    elif content is not None:
        path.write_bytes(content)
    env.setenv(FILE, str(path))
    with pytest.raises(SecretFileError) as error:
        secret_from_env(NAME, strict=True)
    text = str(error.value)
    assert FILE in text
    assert error.value.variable == FILE
    assert 'private-' not in text and str(tmp_path) not in text
    # No chained exception either: its text has the path.
    assert error.value.__cause__ is None
    assert error.value.__context__ is None or error.value.__suppress_context__
    assert secret_env.secret_file_errors() == [text]
    assert secret_env.secret_file_errors(names=('ASR_API_KEY',)) == []


@pytest.mark.parametrize('content', BAD_FILES)
def test_a_lenient_read_warns_once_and_gives_the_unset_value(env, tmp_path, caplog, content):
    path = tmp_path / 'private-path'
    if content == 'directory':
        path.mkdir()
    elif content is not None:
        path.write_bytes(content)
    env.setenv(FILE, str(path))
    with caplog.at_level(logging.WARNING, logger='src.utils.secret_env'):
        assert secret_from_env(NAME) == ''
        assert secret_from_env(NAME, None) is None
        with secret_env.unreadable_files_as_unset():
            assert secret_from_env(NAME, 'fallback', strict=True) == 'fallback'
    records = [r for r in caplog.records if r.name == 'src.utils.secret_env']
    assert len(records) == 1 and records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert FILE in message and NAME in message
    assert 'private-' not in message and str(tmp_path) not in message
    # Outside the block a strict read raises again.
    with pytest.raises(SecretFileError):
        secret_from_env(NAME, strict=True)


def test_the_warning_returns_after_the_file_was_readable_again(env, tmp_path, caplog):
    path = tmp_path / 'key'
    env.setenv(FILE, str(path))
    with caplog.at_level(logging.WARNING, logger='src.utils.secret_env'):
        assert secret_from_env(NAME) == ''
        path.write_text('value\n', encoding='utf-8')
        assert secret_from_env(NAME) == 'value'
        path.unlink()
        assert secret_from_env(NAME) == ''
    assert len([r for r in caplog.records if r.name == 'src.utils.secret_env']) == 2


def test_only_the_listed_secrets_have_the_file_form(env, tmp_path):
    env.setenv('TEXT_MODEL_BASE_URL_FILE', _write(tmp_path, 'http://file.lan/v1\n'))
    with pytest.raises(KeyError):
        secret_from_env('TEXT_MODEL_BASE_URL')
    # Not a secret: an identifier that the admin page shows as it is.
    assert 'TENCENT_SECRET_ID' not in SECRET_NAMES
    # The session key file has its own meaning (src/utils/security.py).
    assert 'SECRET_KEY' not in SECRET_NAMES
    assert len(set(SECRET_NAMES)) == len(SECRET_NAMES)


def test_the_test_suite_clears_every_secret_file_variable():
    """A NAME_FILE of a developer's .env would stop the import of src.app in the tests."""
    import ast
    with open(os.path.join(ROOT, 'conftest.py'), encoding='utf-8') as f:
        text = f.read()
    start = text.index('SECRET_FILE_BASE_NAMES = (') + len('SECRET_FILE_BASE_NAMES = ')
    names = ast.literal_eval(text[start:text.index(')', start) + 1])
    assert names == tuple(SECRET_NAMES)
    assert 'os.environ[_var + "_FILE"] = ""' in text


# --------------------------------------------------- one read path per secret


@pytest.mark.parametrize('role, name', [
    ('text', 'TEXT_MODEL_API_KEY'), ('chat', 'CHAT_MODEL_API_KEY'),
    ('translation', 'TRANSLATION_MODEL_API_KEY'),
])
def test_a_model_key_file_reaches_the_request_configuration_and_the_client(env, ctx, tmp_path, role, name):
    path = tmp_path / 'key'
    path.write_text('# key of the provider\nfile-key\n', encoding='utf-8')
    env.setenv('TEXT_MODEL_BASE_URL', 'http://text.lan/v1')
    env.setenv('TEXT_MODEL_NAME', 'text-model')
    if role != 'text':
        env.setenv(f'{role.upper()}_MODEL_NAME', f'{role}-model')
        env.setenv(f'{role.upper()}_MODEL_BASE_URL', f'http://{role}.lan/v1')
    env.setenv(file_variable(name), str(path))
    llm_config.clear_client_cache()

    assert llm_config.resolve_config(role, reveal_key=True)['api_key'] == 'file-key'
    assert llm_config.resolve_config(role)['api_key'] == llm_config.MASKED_API_KEY
    assert llm_config.get_client(role).api_key == 'file-key'
    from src.services import llm
    assert getattr(llm, name) == 'file-key'

    # The file is read again on the next request, like the variable.
    path.write_text('rotated-key\n', encoding='utf-8')
    assert llm_config.get_client(role).api_key == 'rotated-key'
    # The variable wins as soon as it has a value.
    env.setenv(name, 'env-key')
    assert llm_config.resolve_config(role, reveal_key=True)['api_key'] == 'env-key'


def test_a_text_key_file_alone_configures_the_text_model(env, ctx, tmp_path):
    env.setenv('TEXT_MODEL_BASE_URL', '')
    assert llm_config.resolve_config('text')['configured'] is False
    env.setenv('TEXT_MODEL_API_KEY_FILE', _write(tmp_path, 'file-key\n'))
    assert llm_config.resolve_config('text')['configured'] is True


@pytest.mark.parametrize('connector, name, field', [
    ('funasr', 'ASR_API_KEY', 'api_key'),
    ('asr_endpoint', 'ASR_API_KEY', 'api_key'),
    ('tencent_asr', 'TENCENT_SECRET_KEY', 'secret_key'),
    ('openai_transcribe', 'TRANSCRIPTION_API_KEY', 'api_key'),
])
def test_a_transcription_secret_file_reaches_the_connector_config(asr_env, tmp_path, connector, name, field):
    build = get_registry()._build_config_from_env
    asr_env.setenv(file_variable(name), str(tmp_path / 'missing'))
    asr_env.setenv(name, 'env-secret')
    assert build(connector)[field] == 'env-secret'
    asr_env.setenv(name, '')
    with pytest.raises(ConfigurationError, match=file_variable(name)) as error:
        build(connector)
    assert str(tmp_path) not in str(error.value)
    asr_env.setenv(file_variable(name), _write(tmp_path, '﻿file-secret\n'))
    assert build(connector)[field] == 'file-secret'


def test_the_tencent_secret_file_reaches_the_connector(asr_env, tmp_path):
    asr_env.setenv('TRANSCRIPTION_CONNECTOR', 'tencent_asr')
    asr_env.setenv('TENCENT_SECRET_ID', 'env-id')
    asr_env.setenv('TENCENT_SECRET_KEY_FILE', _write(tmp_path, 'file-secret\n'))
    connector = get_registry().initialize_from_env()
    assert (connector.secret_id, connector.secret_key) == ('env-id', 'file-secret')


def test_the_smtp_password_file_reaches_the_mail_configuration(env, ctx, tmp_path):
    from src.services import email
    env.setenv('SMTP_HOST', 'mail.lan')
    env.setenv('SMTP_USERNAME', 'speakr')
    assert email.is_smtp_configured() is False
    env.setenv('SMTP_PASSWORD_FILE', _write(tmp_path, 'file-password\n'))
    assert email.get_email_config()['smtp_password'] == 'file-password'
    assert email.is_smtp_configured() is True


def test_the_oidc_client_secret_file_reaches_the_sso_configuration(env, tmp_path):
    from src.auth import sso
    assert sso.get_sso_config()['client_secret'] is None
    env.setenv('SSO_CLIENT_SECRET_FILE', _write(tmp_path, 'file-secret\n'))
    assert sso.get_sso_config()['client_secret'] == 'file-secret'
    env.setenv('SSO_CLIENT_SECRET', 'env-secret')
    assert sso.get_sso_config()['client_secret'] == 'env-secret'


@pytest.mark.parametrize('provider', ['attendee', 'vexa'])
def test_the_meeting_bot_secret_files_reach_the_adapter(env, ctx, tmp_path, provider):
    from src.services.meeting_bots import service
    env.setenv('MEETING_BOT_PROVIDER', provider)
    env.setenv('MEETING_BOT_API_URL', 'http://bots.lan')
    env.setenv('APP_BASE_URL', 'https://speakr.lan')
    adapter = service.get_adapter()
    assert (adapter.api_key, adapter.webhook_secret, adapter.callback_url) == ('', '', None)
    env.setenv('MEETING_BOT_API_KEY_FILE', _write(tmp_path, 'file-key\n', 'key'))
    env.setenv('MEETING_BOT_WEBHOOK_SECRET_FILE', _write(tmp_path, 'file-webhook-secret\n', 'hook'))
    adapter = service.get_adapter()
    assert adapter.api_key == 'file-key'
    assert adapter.webhook_secret == 'file-webhook-secret'
    assert adapter.callback_url == 'https://speakr.lan' + service.webhook_path(provider)


_IMPORT_TIME_SCRIPT = """
import json
from src.config import app_config
from src.services import embeddings
from src.services.storage.factory import load_storage_settings_from_env
settings = load_storage_settings_from_env()
print(json.dumps({
    'S3_ACCESS_KEY_ID': settings.s3_access_key_id,
    'S3_SECRET_ACCESS_KEY': settings.s3_secret_access_key,
    'S3_SESSION_TOKEN': settings.s3_session_token,
    'SMTP_PASSWORD': app_config.SMTP_PASSWORD,
    'EMBEDDING_API_KEY': embeddings.EMBEDDING_API_KEY,
}))
"""


def test_the_secrets_read_at_import_time_come_from_their_files(env, tmp_path):
    """The S3 credentials, the embedding key and app_config.SMTP_PASSWORD are module constants."""
    names = ('S3_ACCESS_KEY_ID', 'S3_SECRET_ACCESS_KEY', 'S3_SESSION_TOKEN', 'SMTP_PASSWORD',
             'EMBEDDING_API_KEY')
    child = dict(os.environ)
    for name in names:
        child[name] = ''
        child[file_variable(name)] = _write(tmp_path, f'﻿# note\n file-{name} \n', name)
    # One of them also has an explicit value, which wins.
    child['S3_SESSION_TOKEN'] = 'env-token'
    result = subprocess.run([sys.executable, '-c', _IMPORT_TIME_SCRIPT], cwd=ROOT, env=child,
                            capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stderr[-2000:]
    values = json.loads(result.stdout.strip().splitlines()[-1])
    expected = {name: f'file-{name}' for name in names}
    expected['S3_SESSION_TOKEN'] = 'env-token'
    assert values == expected


def test_the_bootstrap_admin_password_comes_from_its_file(env, tmp_path, capsys):
    sys.path.insert(0, os.path.join(ROOT, 'scripts'))
    import docker_create_admin
    from src.app import bcrypt
    suffix = uuid.uuid4().hex[:8]
    env.setenv('ADMIN_USERNAME', f'boot_{suffix}')
    env.setenv('ADMIN_EMAIL', f'boot_{suffix}@example.com')

    env.setenv('ADMIN_PASSWORD_FILE', str(tmp_path / 'private-missing'))
    with pytest.raises(SystemExit) as stopped:
        docker_create_admin.create_admin_user_from_env()
    assert stopped.value.code == 1
    output = capsys.readouterr().out
    assert 'ADMIN_PASSWORD_FILE' in output and 'private-missing' not in output

    env.setenv('ADMIN_PASSWORD_FILE', _write(tmp_path, 'file-password-123\n'))
    try:
        docker_create_admin.create_admin_user_from_env()
        with app.app_context():
            user = User.query.filter_by(username=f'boot_{suffix}').one()
            assert user.is_admin
            assert bcrypt.check_password_hash(user.password, 'file-password-123')
    finally:
        with app.app_context():
            User.query.filter_by(username=f'boot_{suffix}').delete()
            db.session.commit()
    assert 'file-password-123' not in capsys.readouterr().out


@pytest.mark.skipif(shutil.which('bash') is None, reason='the entrypoint is a bash script')
@pytest.mark.parametrize('extra, creates', [
    ({'ADMIN_PASSWORD': 'p'}, True), ({'ADMIN_PASSWORD_FILE': '/run/secrets/p'}, True), ({}, False),
])
def test_the_entrypoint_creates_the_admin_with_a_password_file_too(extra, creates):
    with open(os.path.join(ROOT, 'scripts', 'docker-entrypoint.sh'), encoding='utf-8') as f:
        condition = next(line for line in f if line.startswith('if ') and 'ADMIN_USERNAME' in line)
    child = {'PATH': os.environ['PATH'], 'ADMIN_USERNAME': 'admin', 'ADMIN_EMAIL': 'a@local.test', **extra}
    result = subprocess.run(['bash', '-c', condition + ' echo create; fi'], env=child,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert (result.stdout.strip() == 'create') is creates


def test_every_listed_secret_has_a_read_path_in_the_code():
    """A name in SECRET_NAMES without a secret_from_env call would be documented and dead."""
    text = ''
    for base in ('src', 'scripts'):
        for directory, _, files in os.walk(os.path.join(ROOT, base)):
            for name in files:
                if name.endswith('.py') and name != 'secret_env.py':
                    with open(os.path.join(directory, name), encoding='utf-8', errors='ignore') as f:
                        text += f.read()
    for name in SECRET_NAMES:
        if name in ('CHAT_MODEL_API_KEY', 'TRANSLATION_MODEL_API_KEY'):
            continue  # llm_config builds {prefix}_MODEL_API_KEY
        assert (f"secret_from_env('{name}'" in text or f'secret_from_env("{name}"' in text
                or f"_env('{name}'" in text), name
        # And no plain read of the variable is left beside it.
        assert f"environ.get('{name}'" not in text and f'environ.get("{name}"' not in text, name


# -------------------------------------------------------------------- masking


def test_the_admin_llm_page_masks_a_key_from_a_file(env, admin_client, tmp_path):
    env.setenv('TEXT_MODEL_BASE_URL', 'http://text.lan/v1')
    env.setenv('TEXT_MODEL_API_KEY_FILE', _write(tmp_path, 'file-text-secret\n', 'text'))
    env.setenv('CHAT_MODEL_NAME', 'chat-model')
    env.setenv('CHAT_MODEL_BASE_URL', 'http://chat.lan/v1')
    env.setenv('CHAT_MODEL_API_KEY_FILE', _write(tmp_path, 'file-chat-secret\n', 'chat'))
    response = admin_client.get('/admin/llm-config')
    body = response.get_json()
    assert response.status_code == 200
    for role in ('text', 'chat'):
        assert body['roles'][role]['source'] == 'environment'
        assert body['roles'][role]['api_key'] == llm_config.MASKED_API_KEY
    assert 'file-text-secret' not in response.get_data(as_text=True)
    assert 'file-chat-secret' not in response.get_data(as_text=True)
    assert str(tmp_path) not in response.get_data(as_text=True)
    # Nothing was stored: the models of the database are still empty.
    assert body['models'] == []
    with app.app_context():
        assert SystemSetting.query.filter_by(key=llm_config.SETTING_KEY).first() is None


def test_the_admin_asr_page_masks_secrets_from_files_and_import_stores_no_copy(asr_env, admin_client, tmp_path):
    path = tmp_path / 'tencent'
    path.write_text('file-tencent-secret\n', encoding='utf-8')
    asr_env.setenv('TRANSCRIPTION_CONNECTOR', 'tencent_asr')
    asr_env.setenv('TENCENT_SECRET_ID', 'env-id')
    asr_env.setenv('TENCENT_SECRET_KEY_FILE', str(path))
    response = admin_client.get('/admin/asr-config')
    environment = response.get_json()['environment']
    assert environment['connector'] == 'tencent_asr'
    assert environment['config']['secret_key'] == ac.MASKED_API_KEY
    assert 'file-tencent-secret' not in response.get_data(as_text=True)
    assert str(tmp_path) not in response.get_data(as_text=True)

    with app.app_context():
        profile_id = ac.import_from_environment().profile['id']
        row = SystemSetting.query.filter_by(key=ac.SETTING_KEY).one()
        assert 'file-tencent-secret' not in row.value
        stored = next(p for p in json.loads(row.value)['models'] if p['id'] == profile_id)
        # The profile reads the file when it runs, so a replaced file reaches it.
        path.write_text('rotated-secret\n', encoding='utf-8')
        assert ac.runtime_config(stored)['secret_key'] == 'rotated-secret'
        listed = ac.list_models()
        assert listed[0]['config']['secret_key'] == ac.MASKED_API_KEY
        assert 'rotated-secret' not in json.dumps(listed)


def test_the_funasr_key_from_a_file_is_masked(asr_env, ctx, tmp_path):
    asr_env.setenv('TRANSCRIPTION_CONNECTOR', 'funasr')
    asr_env.setenv('ASR_BASE_URL', 'https://dashscope.aliyuncs.com/api/v1')
    asr_env.setenv('ASR_API_KEY_FILE', _write(tmp_path, 'file-dashscope-key\n'))
    profile = ac.environment_profile()
    assert profile['config']['api_key'] == ac.MASKED_API_KEY
    assert 'file-dashscope-key' not in json.dumps(profile)
    assert ac.environment_profile(reveal_key=True)['config']['api_key'] == 'file-dashscope-key'


# ------------------------------------------------------- the start of the app


def test_the_start_stops_with_a_logged_error_when_a_secret_file_is_missing(asr_env, tmp_path, caplog):
    from src.config import app_config
    asr_env.setenv('TRANSCRIPTION_API_KEY_FILE', str(tmp_path / 'private-missing'))
    with caplog.at_level(logging.ERROR):
        with pytest.raises(SystemExit) as stopped:
            app_config.initialize_config(app)
    assert stopped.value.code == 1
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert any('TRANSCRIPTION_API_KEY_FILE' in message for message in errors)
    assert 'private-missing' not in caplog.text and str(tmp_path) not in caplog.text
    assert 'Traceback' not in caplog.text and not any(r.exc_info for r in caplog.records)


@pytest.mark.parametrize('name', [n for n in SECRET_NAMES if n != 'TRANSCRIPTION_API_KEY'])
def test_the_start_check_covers_every_secret_file(asr_env, tmp_path, caplog, name):
    from src.config import app_config
    asr_env.setenv('TRANSCRIPTION_API_KEY', 'env-key')
    asr_env.setenv(file_variable(name), _write(tmp_path, '# no value here\n', 'private-empty'))
    with caplog.at_level(logging.ERROR):
        with pytest.raises(SystemExit) as stopped:
            app_config.initialize_config(app)
    assert stopped.value.code == 1
    assert file_variable(name) in caplog.text
    assert 'private-empty' not in caplog.text


def test_the_legacy_validation_ends_the_same_way(asr_env, tmp_path, caplog):
    """The fallback of initialize_config read the key again and raised ConfigurationError."""
    from src.config import app_config
    asr_env.setattr(app_config, 'USE_ASR_ENDPOINT', False)
    asr_env.setattr(app_config, 'transcription_base_url', 'http://env.lan/v1')
    asr_env.setenv('TRANSCRIPTION_API_KEY_FILE', _write(tmp_path, b'private-value\xff', 'private-path'))
    with caplog.at_level(logging.ERROR):
        with pytest.raises(SystemExit) as stopped:
            app_config._validate_legacy_transcription_config(app)
    assert stopped.value.code == 1
    assert 'TRANSCRIPTION_API_KEY_FILE' in caplog.text
    assert 'private-' not in caplog.text


@pytest.mark.slow
def test_a_real_start_with_a_missing_key_file_exits_without_a_traceback(tmp_path):
    child = dict(os.environ)
    child.update({
        'SQLALCHEMY_DATABASE_URI': f"sqlite:///{tmp_path / 'start.db'}",
        'UPLOAD_FOLDER': str(tmp_path / 'uploads'),
        'CONFIG_DIR': str(tmp_path / 'config'),
        'SPEAKR_SKIP_BACKGROUND_TASKS': 'true',
        'TRANSCRIPTION_CONNECTOR': 'openai_transcribe',
        'TRANSCRIPTION_API_KEY': '',
        'TRANSCRIPTION_API_KEY_FILE': str(tmp_path / 'private-missing-key'),
    })
    result = subprocess.run([sys.executable, '-c', 'import src.app'], cwd=ROOT, env=child,
                            capture_output=True, text=True, timeout=600)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output[-3000:]
    assert 'Traceback' not in output, output[-3000:]
    assert 'TRANSCRIPTION_API_KEY_FILE' in output
    assert 'private-missing-key' not in output


# ----------------------------------------- a file that disappears at runtime


@pytest.mark.parametrize('connector', ['openasr', 'audiocpp', 'vibevoice'])
def test_an_unreadable_key_file_at_runtime_gives_the_connector_of_an_unset_key(
        asr_env, ctx, tmp_path, caplog, connector):
    asr_env.setenv('TRANSCRIPTION_CONNECTOR', connector)
    asr_env.setenv('TRANSCRIPTION_MODEL', 'env-model')
    unset = ac.environment_profile(reveal_key=True)
    unset_connector, unset_model = ac._environment_connector()

    asr_env.setenv('TRANSCRIPTION_API_KEY_FILE', str(tmp_path / 'private-gone'))
    with caplog.at_level(logging.WARNING, logger='src.utils.secret_env'):
        profile = ac.environment_profile(reveal_key=True)
        built, model = ac._environment_connector()
        legacy, legacy_model = ac._legacy_connector('other-model')
        named, named_model = ac.resolve_asr_connector(f'env:{ac.env_connector_name(connector)}:env-model')

    # The environment row is the one of an unset key, not a missing row.
    assert profile == unset
    assert profile['config']['base_url'] == 'http://env.lan/v1'
    assert not profile['config'].get('api_key')
    # The connector has the address and the model of the environment, not an empty config.
    assert (model, legacy_model, named_model) == ('env-model', 'other-model', 'env-model')
    assert unset_model == 'env-model'
    for candidate in (built, legacy, named):
        assert type(candidate) is type(unset_connector)
        if hasattr(unset_connector, 'base_url'):
            assert candidate.base_url == unset_connector.base_url
            assert 'env.lan' in candidate.base_url
        if hasattr(unset_connector, 'api_key'):
            assert not candidate.api_key
    warnings = [r.getMessage() for r in caplog.records if r.name == 'src.utils.secret_env']
    assert len(warnings) == 1 and 'TRANSCRIPTION_API_KEY_FILE' in warnings[0]
    assert 'private-gone' not in caplog.text
