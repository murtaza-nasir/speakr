"""Secrets from the environment, or from a file the environment names.

A secret NAME is the value of the environment variable NAME. When NAME is
unset or blank and NAME_FILE names a file, the secret is the first line of
that file that is neither blank nor a ``#`` comment, without surrounding
whitespace. This is the form of Docker and Kubernetes secrets, which are
mounted as files (``/run/secrets/<name>``).

SECRET_NAMES lists every variable that has the file form. A name that is not
listed is refused, so the file form cannot spread to settings that are not
secrets. SECRET_KEY_FILE is not part of this module: it names the file where
a generated session key is stored (src/utils/security.py).

Error and log texts name the variable only. The path, the file content and
the text of a decoding error can each hold part of a credential.
"""

import contextlib
import contextvars
import logging
import os

logger = logging.getLogger(__name__)

# Every secret that can be given as NAME or as NAME_FILE.
SECRET_NAMES = (
    'ADMIN_PASSWORD',
    'TEXT_MODEL_API_KEY',
    'CHAT_MODEL_API_KEY',
    'TRANSLATION_MODEL_API_KEY',
    'TRANSCRIPTION_API_KEY',
    'ASR_API_KEY',
    'TENCENT_SECRET_KEY',
    'EMBEDDING_API_KEY',
    'SMTP_PASSWORD',
    'SSO_CLIENT_SECRET',
    'LDAP_BIND_PASSWORD',
    'S3_ACCESS_KEY_ID',
    'S3_SECRET_ACCESS_KEY',
    'S3_SESSION_TOKEN',
    'MEETING_BOT_API_KEY',
    'MEETING_BOT_WEBHOOK_SECRET',
    'MS_CALENDAR_CLIENT_SECRET',
)

FILE_SUFFIX = '_FILE'

# True while a caller asked for an unreadable file to count as an unset secret.
_lenient = contextvars.ContextVar('secret_env_lenient', default=False)
# (variable, message) pairs already logged, so that a value that is read on
# every request does not fill the log while its file stays unreadable.
_reported = set()


class SecretFileError(ValueError):
    """NAME_FILE is set and gives no secret. The text names the variable only."""

    def __init__(self, variable, message):
        super().__init__(message)
        self.variable = variable


def file_variable(name):
    """The name of the variable that holds the path of the file of ``name``."""
    return name + FILE_SUFFIX


def _first_value(path):
    # utf-8-sig drops the byte-order mark that some editors write at the
    # start of a file; without it the mark would become part of the secret.
    with open(path, encoding='utf-8-sig') as stream:
        for line in stream:
            value = line.strip()
            if value and not value.startswith('#'):
                return value
    return None


def _read(name):
    """(value, found): the secret of ``name``, and whether one is configured."""
    if name not in SECRET_NAMES:
        raise KeyError(f'{name} has no {FILE_SUFFIX} form (see SECRET_NAMES)')
    value = os.environ.get(name)
    # An explicit value always wins, and it is returned unchanged.
    if value is not None and value.strip():
        return value, True
    variable = file_variable(name)
    path = os.environ.get(variable)
    if not path:
        return value, value is not None
    try:
        found = _first_value(path)
    except (OSError, ValueError):
        raise SecretFileError(variable, f'Could not read {variable}') from None
    if found is None:
        raise SecretFileError(variable, f'{variable} contains no value')
    return found, True


def secret_from_env(name, default='', *, strict=False):
    """The secret ``name``: the variable itself, else the file of NAME_FILE.

    Without either, ``default``. With ``strict`` a file that cannot be read,
    is not UTF-8 or holds no value raises SecretFileError. Otherwise such a
    file is logged once as a warning and the secret counts as unset, which is
    also what a strict read gives inside ``unreadable_files_as_unset()``.
    """
    try:
        value, found = _read(name)
    except SecretFileError as error:
        if strict and not _lenient.get():
            raise
        key = (error.variable, str(error))
        if key not in _reported:
            _reported.add(key)
            logger.warning('%s; %s is treated as unset.', error, name)
        return default
    _reported.difference_update({key for key in _reported if key[0] == file_variable(name)})
    return value if found else default


@contextlib.contextmanager
def unreadable_files_as_unset():
    """Strict reads inside the block log a warning and give an unset secret."""
    token = _lenient.set(True)
    try:
        yield
    finally:
        _lenient.reset(token)


def secret_file_errors(names=SECRET_NAMES):
    """One message per NAME_FILE that is in use and gives no secret.

    The startup check: a secret that is expected from a file and is not there
    is a configuration error, not a secret that is quietly empty.
    """
    errors = []
    for name in names:
        try:
            _read(name)
        except SecretFileError as error:
            errors.append(str(error))
    return errors
