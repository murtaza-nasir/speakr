"""
Security utilities for password validation and other security functions.

This module provides security-related utility functions for the application.
"""

import os
import re
import secrets
from wtforms.validators import ValidationError
from urllib.parse import urlparse

from src.utils.localization import translate


# The value the app historically fell back to when SECRET_KEY was unset. It is
# a public constant in the source, so it must never be accepted at runtime.
INSECURE_SECRET_KEY = 'default-dev-key-change-in-production'

# Every value that was ever published for SECRET_KEY: the old default and the
# placeholders of the example files and the old deployment guide.
PUBLISHED_SECRET_KEYS = frozenset({
    INSECURE_SECRET_KEY,
    'change-me-to-a-long-random-string',
    'YOUR_VERY_STRONG_RANDOM_SECRET_KEY',
})

# A shorter SECRET_KEY can be guessed offline from a signed cookie. It is
# still accepted, with a warning: a refusal would stop existing installations
# at their next update, and a new key ends every session and disconnects the
# connected calendars.
MIN_SECRET_KEY_BYTES = 32


def secret_key_length_warning(key, action):
    """The warning for a short SECRET_KEY from the environment, or None."""
    size = len((key or '').encode('utf-8'))
    if action != 'env' or size >= MIN_SECRET_KEY_BYTES:
        return None
    return (
        f"SECRET_KEY is short ({size} bytes; at least {MIN_SECRET_KEY_BYTES} are recommended). "
        "This key signs session cookies and password-reset tokens, and a short value can be "
        "guessed. Set a random value, e.g. "
        "`python -c \"import secrets; print(secrets.token_hex(32))\"`. After the change, "
        "users must sign in again and connect their Outlook calendars again."
    )


def resolve_secret_key(env_key, db_uri, key_file=None,
                       instance_dir_fallback='/data/instance',
                       token_factory=None):
    """Resolve a Flask SECRET_KEY without any Flask/logging dependency.

    This key signs the session cookie and the itsdangerous email/password-reset
    tokens, so a known value allows session and reset-token forgery. Resolution:

    1. A published value (``PUBLISHED_SECRET_KEYS``) is refused (raises
       ``ValueError``).
    2. Any other ``env_key`` is used as-is. See ``secret_key_length_warning``
       for a short one.
    3. Otherwise a strong key is generated once and persisted next to the
       instance data (``key_file``, or ``<instance_dir>/secret_key``) so it is
       stable across restarts and captured by a normal data-volume backup.

    Returns ``(key, action)`` with action in
    {'env', 'persisted', 'generated', 'ephemeral'}. Pure and unit-testable;
    ``token_factory`` defaults to a 256-bit hex token and is injectable.
    """
    if token_factory is None:
        token_factory = lambda: secrets.token_hex(32)

    env_key = (env_key or '').strip()
    if env_key in PUBLISHED_SECRET_KEYS:
        raise ValueError(
            f"SECRET_KEY is set to a published example value ('{env_key}'), which is "
            "insecure. This key signs session cookies and "
            "password-reset tokens; a known value lets anyone forge an admin "
            "session. Set SECRET_KEY to a strong random value, e.g. "
            "`python -c \"import secrets; print(secrets.token_hex(32))\"`."
        )
    if env_key:
        return env_key, 'env'

    if not key_file:
        if db_uri and db_uri.startswith('sqlite'):
            db_path = db_uri.split('sqlite:///', 1)[-1]
            instance_dir = os.path.dirname(db_path) or '.'
        else:
            instance_dir = instance_dir_fallback
        key_file = os.path.join(instance_dir, 'secret_key')

    # Reuse a previously-persisted key if present.
    try:
        with open(key_file, 'r') as fh:
            existing = fh.read().strip()
        if existing:
            return existing, 'persisted'
    except OSError:
        pass

    new_key = token_factory()
    try:
        os.makedirs(os.path.dirname(key_file) or '.', exist_ok=True)
        # O_EXCL so concurrent workers don't clobber each other.
        fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, new_key.encode())
        finally:
            os.close(fd)
        return new_key, 'generated'
    except FileExistsError:
        # Lost the create race to another worker — use the key it wrote.
        try:
            with open(key_file, 'r') as fh:
                persisted = fh.read().strip()
            if persisted:
                return persisted, 'persisted'
        except OSError:
            pass
        return new_key, 'ephemeral'
    except OSError:
        return new_key, 'ephemeral'


# bcrypt reads no more than this of a password, and bcrypt 5 raises for a longer one
MAX_PASSWORD_BYTES = 72


def bcrypt_input(password):
    """The bytes of a password to compare with a stored hash.

    Before bcrypt 5 the rest of a longer password was left out when it was
    stored, and it is left out here too: such a password still opens its
    account, and a comparison takes the same time for every length."""
    return (password or '').encode('utf-8')[:MAX_PASSWORD_BYTES]


def password_check(form, field):
    """
    Custom WTForms validator for password strength.

    Validates that passwords meet security requirements:
    - At least 8 characters and at most 72 bytes long
    - Contains at least one uppercase letter
    - Contains at least one lowercase letter
    - Contains at least one number
    - Contains at least one special character

    Args:
        form: WTForms form object
        field: WTForms field object containing the password

    Raises:
        ValidationError: If password doesn't meet requirements
    """
    password = field.data
    if len(password) < 8:
        raise ValidationError(translate('server.password.tooShort'))
    if len(password.encode('utf-8')) > MAX_PASSWORD_BYTES:
        raise ValidationError(translate('server.password.tooLong', max=MAX_PASSWORD_BYTES))
    if not re.search(r'[A-Z]', password):
        raise ValidationError(translate('server.password.needsUppercase'))
    if not re.search(r'[a-z]', password):
        raise ValidationError(translate('server.password.needsLowercase'))
    if not re.search(r'[0-9]', password):
        raise ValidationError(translate('server.password.needsNumber'))
    if not re.search(r'[!@#$%^&*(),.?":{}|<>]', password):
        raise ValidationError(translate('server.password.needsSpecial'))


# --- URL Security ---

def is_safe_url(target):
    """Return True only for local relative paths.

    Rejects scheme-relative URLs (``//evil.com``), backslash-prefixed URLs
    (``\\evil.com``), absolute URLs, and anything with a scheme or netloc.
    The validator runs against the raw value so the same string can be passed
    to ``redirect()`` without the parser-mismatch open-redirect class.
    """
    if not target or not isinstance(target, str):
        return False
    if not target.startswith('/'):
        return False
    if target.startswith('//') or target.startswith('/\\'):
        return False
    if '\\' in target:
        return False
    if any(ord(ch) < 0x20 for ch in target):
        return False
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc:
        return False
    return True

