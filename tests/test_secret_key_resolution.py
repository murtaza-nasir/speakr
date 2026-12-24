"""Unit tests for SECRET_KEY resolution (security hardening).

The app used to fall back to a hardcoded constant when SECRET_KEY was unset.
That constant signs session cookies and password-reset tokens, so a known
value lets anyone forge an admin session. resolve_secret_key refuses the
published values, uses any other env key as-is (with a warning for a short one),
and otherwise generates+persists a strong per-deployment key.
"""

import os
import re
import secrets
import subprocess
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.utils.security import (INSECURE_SECRET_KEY, PUBLISHED_SECRET_KEYS, resolve_secret_key,
                                secret_key_length_warning)


def test_real_env_key_is_used_verbatim():
    key, action = resolve_secret_key('a-real-strong-key-for-session-signing',
                                     'sqlite:////tmp/x.db')
    assert key == 'a-real-strong-key-for-session-signing'
    assert action == 'env'


def test_insecure_default_is_refused():
    with pytest.raises(ValueError) as exc:
        resolve_secret_key(INSECURE_SECRET_KEY, 'sqlite:////tmp/x.db')
    assert 'insecure' in str(exc.value).lower()


@pytest.mark.parametrize('value', sorted(PUBLISHED_SECRET_KEYS))
def test_every_published_value_is_refused(value):
    for given in (value, f'  {value} '):
        with pytest.raises(ValueError) as exc:
            resolve_secret_key(given, 'sqlite:////tmp/x.db')
        assert 'token_hex(32)' in str(exc.value)


def test_the_placeholders_of_the_example_files_are_refused():
    """A placeholder added to an example file later must be in the list too."""
    config = os.path.join(ROOT, 'config')
    for name in sorted(os.listdir(config)):
        with open(os.path.join(config, name), encoding='utf-8') as fh:
            for value in re.findall(r'^#?\s*SECRET_KEY=(\S+)', fh.read(), re.M):
                assert value in PUBLISHED_SECRET_KEYS, (name, value)


@pytest.mark.parametrize('value, warned', [
    ('qwxz', True), ('a' * 31, True), ('a' * 32, False), (secrets.token_hex(32), False),
    # 'é' is 2 bytes in UTF-8: the bytes are counted, not the characters.
    ('é' * 16, False), ('é' * 15 + 'a', True),
    ('  ' + 'a' * 31 + '  ', True),
])
def test_a_short_env_key_is_used_with_a_warning(value, warned):
    key, action = resolve_secret_key(value, 'sqlite:////tmp/x.db')
    assert (key, action) == (value.strip(), 'env')
    warning = secret_key_length_warning(key, action)
    assert (warning is not None) is warned
    if warned:
        assert key not in warning and 'token_hex(32)' in warning


@pytest.mark.slow
@pytest.mark.parametrize('value, starts, logged', [
    ('a-short-key', True, True), ('b' * 40, True, False),
    ('change-me-to-a-long-random-string', False, False)])
def test_the_start_of_the_application(tmp_path, value, starts, logged):
    env = dict(os.environ, SECRET_KEY=value, SQLALCHEMY_DATABASE_URI=f"sqlite:///{tmp_path / 't.db'}",
               UPLOAD_FOLDER=str(tmp_path / 'uploads'), SPEAKR_SKIP_BACKGROUND_TASKS='true')
    done = subprocess.run([sys.executable, '-c', 'from src.app import app; print("STARTED")'], cwd=ROOT,
                          env=env, capture_output=True, text=True, timeout=120)
    output = done.stdout + done.stderr
    assert ('STARTED' in done.stdout) is starts, output[-2000:]
    assert ('SECRET_KEY is short' in output) is logged
    assert ('published example value' in output) is (not starts)
    if logged:
        assert value not in output


def test_short_persisted_key_is_still_reused(tmp_path):
    key_file = tmp_path / 'secret_key'
    key_file.write_text('short-persisted-key')
    key, action = resolve_secret_key(None, 'sqlite:///x.db',
                                      key_file=str(key_file))
    assert key == 'short-persisted-key'
    assert action == 'persisted'


def test_unset_generates_and_persists_key(tmp_path):
    key_file = str(tmp_path / 'secret_key')
    key, action = resolve_secret_key('', 'sqlite:////ignored.db', key_file=key_file)
    assert action == 'generated'
    assert len(key) >= 32
    # Persisted with the exact value and owner-only permissions.
    assert os.path.exists(key_file)
    with open(key_file) as fh:
        assert fh.read().strip() == key
    assert (os.stat(key_file).st_mode & 0o777) == 0o600


def test_second_call_reads_the_persisted_key(tmp_path):
    key_file = str(tmp_path / 'secret_key')
    first, a1 = resolve_secret_key(None, 'sqlite:///x.db', key_file=key_file)
    second, a2 = resolve_secret_key(None, 'sqlite:///x.db', key_file=key_file)
    assert a1 == 'generated'
    assert a2 == 'persisted'
    assert first == second  # stable across restarts


def test_none_env_var_is_treated_as_unset(tmp_path):
    key, action = resolve_secret_key(None, 'sqlite:///x.db',
                                     key_file=str(tmp_path / 'k'))
    assert action == 'generated'
    assert key


def test_key_file_derived_from_sqlite_instance_dir(tmp_path):
    # No explicit key_file: it should land next to the sqlite database.
    db = tmp_path / 'instance' / 'transcriptions.db'
    db.parent.mkdir(parents=True)
    key, action = resolve_secret_key('', f'sqlite:////{db}')
    assert action == 'generated'
    assert (tmp_path / 'instance' / 'secret_key').exists()


def test_ephemeral_when_persistence_fails(tmp_path):
    # key_file points into a path that cannot be created (a file as a dir).
    blocker = tmp_path / 'blocker'
    blocker.write_text('x')
    key, action = resolve_secret_key('', 'sqlite:///x.db',
                                     key_file=str(blocker / 'sub' / 'secret_key'))
    assert action == 'ephemeral'
    assert key  # still returns a usable key, never the insecure default
    assert key != INSECURE_SECRET_KEY


def test_generated_keys_are_unique():
    seen = set()
    for _ in range(5):
        with tempfile.TemporaryDirectory() as d:
            key, _ = resolve_secret_key('', 'sqlite:///x.db',
                                        key_file=os.path.join(d, 'k'))
            seen.add(key)
    assert len(seen) == 5
