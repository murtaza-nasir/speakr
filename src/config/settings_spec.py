"""Pure settings declarations and environment parsing.

This module owns the pure part of configuration: the declaration shape of a
hot setting, its type and boolean parsing rules, and the declarations of
environment-only boolean flags. It imports only the standard library so that
startup modules (``src.config.app_config``, ``src.init_db``, ``src.app``) can
read it before a Flask application context or database exists.

Hot System Settings themselves (``SETTINGS``, ``BY_KEY``, ...) stay declared in
``src/utils/system_settings.py``, which re-exports the helpers below and adds
the database-backed read/write service. ``tests/test_system_settings_owner.py``
enforces that single declaration point.
"""

import os
import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

STRING = 'string'
INTEGER = 'integer'
BOOLEAN = 'boolean'
FLOAT = 'float'
TYPES = (STRING, INTEGER, BOOLEAN, FLOAT)

TRUE_WORDS = ('true', '1', 'yes')
FALSE_WORDS = ('false', '0', 'no')


@dataclass(frozen=True)
class HotSetting:
    """One hot setting."""

    key: str                    # SystemSetting key
    env: str                    # .env variable; also the module attribute name
    type: str                   # one of TYPES
    default: Any                # value without a saved value and without .env
    description: str            # description of the SystemSetting row
    consumers: tuple[str, ...] = ()     # modules that read it at run time
    choices: tuple[str, ...] = ()       # accepted values of a string, lower case
    choice_error: tuple[str, str | None] | None = None  # (error code, choices parameter) on save
    env_aliases: tuple[str, ...] = ()   # older .env names, read after env
    secret: bool = False        # the value is never returned by an API
    positive: bool = False      # an integer must be greater than zero
    non_negative: bool = False  # an integer must be zero or greater
    exposed: bool = False       # GET /api/config sends it to every signed-in user


class SettingValueError(ValueError):
    """A value the admin save refuses: an api_error code with its parameters."""

    def __init__(self, code, **params):
        super().__init__(code)
        self.code = code
        self.params = params


@dataclass(frozen=True)
class EnvFlag:
    """One boolean .env flag declared outside the hot settings catalog.

    ``default`` applies while the variable is unset. A set value is on only
    when its lower-cased text is ``'true'``; surrounding whitespace is not
    stripped. That is the rule the inline ``os.environ.get(...).lower() ==
    'true'`` reads used, kept here in one place.
    """

    env: str
    default: bool
    description: str = ''

    def parse(self, raw) -> bool:
        return parse_env_bool(raw, self.default)

    def read(self, environ=None) -> bool:
        source = os.environ if environ is None else environ
        return self.parse(source.get(self.env))

    def switched_off(self, environ=None) -> bool:
        """Whether the value turns the feature off: only ``false`` in any case.

        Unset, blank and any other value leave it on. This is the rule of
        application chunking, which disabled itself for ``false`` alone.
        """
        source = os.environ if environ is None else environ
        raw = source.get(self.env)
        return raw is not None and str(raw).lower() == 'false'


ENABLE_INQUIRE_MODE = EnvFlag(
    'ENABLE_INQUIRE_MODE', False,
    'Whether semantic search and Ask Ambrose are enabled.')
ENABLE_CHUNKING = EnvFlag(
    'ENABLE_CHUNKING', True,
    'Whether application-side audio chunking is enabled.')

ENV_FLAGS = MappingProxyType({
    flag.env: flag for flag in (ENABLE_INQUIRE_MODE, ENABLE_CHUNKING)
})


def env_flag(env: str) -> EnvFlag:
    """The declaration of an environment-only boolean flag."""
    return ENV_FLAGS[env]


def parse_env_bool(raw, default: bool = False) -> bool:
    """The rule of an environment-only boolean flag.

    ``None`` (unset) gives ``default``. Any other value is on only when its
    lower-cased text is ``'true'``: mixed case is accepted, blank and
    whitespace around the word are not.
    """
    if raw is None:
        return default
    return str(raw).lower() == 'true'


# --- Parsing -----------------------------------------------------------------

def parse_bool(raw) -> bool:
    """The one boolean rule of .env and saved values: true, 1 or yes in any
    case is on; any other value, blank included, is off."""
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in TRUE_WORDS


def _choice(s: HotSetting, value: str):
    if not s.choices:
        return value
    value = value.lower()
    return value if value in s.choices else None


_EXTENSION_TOKEN = re.compile(r'^[a-z0-9]{1,16}$')
# Commas, semicolons and any whitespace (a new line too) separate the entries.
_EXTENSION_SEPARATORS = re.compile(r'[,;\s]+')


@dataclass(frozen=True)
class AttachmentExtensionList:
    """One reading of allowed_attachment_extensions.

    ``normalized`` is '' when every extension is allowed, 'doc,docx' for a
    list, and None when the text cannot be read. ``extensions`` keeps the
    list order. ``invalid_tokens`` are the entries, as written, that are not
    extensions; one of them makes the whole value unreadable.
    """

    normalized: str | None
    extensions: tuple[str, ...]
    invalid_tokens: tuple[str, ...]

    @property
    def open(self) -> bool:
        return self.normalized == '' and not self.invalid_tokens

    @property
    def invalid(self) -> bool:
        return bool(self.invalid_tokens)


def interpret_attachment_extensions(raw) -> AttachmentExtensionList:
    """The allow-list in ``raw``.

    Commas, semicolons and whitespace separate the entries, and empty pieces
    (a trailing comma, two separators in a row) are ignored: 'pdf docx',
    'pdf; docx' and '.pdf, .docx,' are all 'pdf,docx'. Text without an entry
    (empty, or separators only) allows every extension.

    Each entry is checked strictly: one optional leading dot, then 1 to 16
    letters or digits, in any case. '*.pdf', 'tar.gz' and '../pdf' are not
    extensions. One such entry makes the whole value unreadable; it is never
    dropped, which would leave a list the administrator did not write."""
    text = '' if raw is None else str(raw)
    invalid = []
    seen = []
    for original in _EXTENSION_SEPARATORS.split(text):
        if not original:
            continue
        token = original.lower().removeprefix('.')
        if not _EXTENSION_TOKEN.fullmatch(token):
            if original not in invalid:
                invalid.append(original)
            continue
        if token not in seen:
            seen.append(token)
    if invalid:
        return AttachmentExtensionList(None, (), tuple(invalid))
    return AttachmentExtensionList(','.join(seen), tuple(seen), ())


def _stored_attachment_extensions(text: str):
    """What a source sets: the normalized list, the original text when it
    cannot be read, or None without an entry. An unreadable value must not
    become the empty default, which would allow every extension."""
    parsed = interpret_attachment_extensions(text)
    if parsed.invalid:
        return text
    # Separators without an entry set nothing, as a blank value does.
    return parsed.normalized or None


def _shown_entries(entries, limit=10, width=40):
    """Invalid entries as a message or a log line shows them: at most
    ``limit`` of them, each cut to ``width`` characters."""
    shown = [entry if len(entry) <= width else entry[:width] + '...' for entry in entries[:limit]]
    if len(entries) > limit:
        shown.append('...')
    return shown


def _integer(s: HotSetting, text: str):
    try:
        number = int(text)
    except ValueError:
        return None
    if s.positive and number <= 0:
        return None
    if s.non_negative and number < 0:
        return None
    return number


def parse_env(s: HotSetting, raw) -> Any:
    """An .env text as the declared type; None when it does not set a value."""
    if raw is None:
        return None
    text = str(raw).strip()
    if s.type == BOOLEAN:
        return parse_bool(text)
    if not text:
        return None
    if s.type == INTEGER:
        return _integer(s, text)
    if s.type == FLOAT:
        try:
            return float(text)
        except ValueError:
            return None
    if s.key == 'allowed_attachment_extensions':
        return _stored_attachment_extensions(text)
    return _choice(s, text)


def parse_saved(s: HotSetting, raw) -> Any:
    """A saved value (text, or what SystemSetting.get_setting made of it) as
    the declared type; None when it does not set a value."""
    if raw is None:
        return None
    if s.type == BOOLEAN:
        if isinstance(raw, bool):
            return raw
        return parse_bool(raw) if str(raw).strip() else None
    if isinstance(raw, bool):
        return None
    if s.type == INTEGER:
        return _integer(s, str(raw).strip())
    if s.type == FLOAT:
        if isinstance(raw, (int, float)):
            return float(raw)
        try:
            return float(str(raw).strip())
        except ValueError:
            return None
    text = str(raw).strip()
    if not text:
        return None
    if s.key == 'allowed_attachment_extensions':
        return _stored_attachment_extensions(text)
    return _choice(s, text)


def as_text(key: str, value: Any) -> str:
    """A value as System Settings stores it."""
    if isinstance(value, bool):
        return 'true' if value else 'false'
    return '' if value is None else str(value)
