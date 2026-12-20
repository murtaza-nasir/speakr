"""Shared persistence and URL validation for JSON configuration documents.

The LLM and ASR configuration modules keep their documents in a SystemSetting
row, read them once per app context, and normalize their base URLs the same
way. Only the storage and URL rules live here; each module keeps its own
document schema, error types and log messages.
"""

import copy
import json
from datetime import datetime
from urllib.parse import urlsplit


class BaseUrlError(ValueError):
    """A base URL failed validation; ``reason`` names the rule that failed."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def normalize_http_base_url(value, check=None):
    """Validate an http(s) base URL without trailing slashes.

    ``check`` runs on the stripped URL before the scheme and credential
    checks, matching callers that enforce their own length limit first.
    Raises BaseUrlError with reason 'required', 'scheme' or 'credentials'.
    """
    if not isinstance(value, str) or not value.strip():
        raise BaseUrlError('required')
    value = value.strip().rstrip('/')
    if check is not None:
        value = check(value)
    parts = urlsplit(value)
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        raise BaseUrlError('scheme')
    if parts.username is not None or parts.password is not None:
        raise BaseUrlError('credentials')
    return value


def read_json_setting(setting_key, *, read_error=None, invalid_json=None):
    """The decoded JSON value of a SystemSetting, or None when there is none.

    None also covers an unreadable table, an empty row and invalid JSON;
    ``read_error(error)`` and ``invalid_json()`` let callers log those cases
    with their own message.
    """
    from src.models import SystemSetting

    try:
        row = SystemSetting.query.filter_by(key=setting_key).first()
        raw = row.value if row is not None else None
    except Exception as error:  # noqa: BLE001 - an unreadable table: nothing saved
        if read_error is not None:
            read_error(error)
        return None
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        if invalid_json is not None:
            invalid_json()
        return None


def save_json_setting(setting_key, description, document):
    """Write a JSON document in the current transaction and bump the cache.

    The caller commits. The SystemSetting cache generation changes so readers
    in the same app context reload the document.
    """
    from src.database import db
    from src.models import SystemSetting, system

    value = json.dumps(document, sort_keys=True)
    row = SystemSetting.query.filter_by(key=setting_key).first()
    if row is None:
        db.session.add(SystemSetting(key=setting_key, value=value,
                                     description=description, setting_type='string'))
    else:
        row.value = value
        row.description = description
        row.updated_at = datetime.utcnow()
    db.session.flush()
    system._SYSTEM_SETTING_CACHE_GENERATION += 1


def load_cached_json_document(cache_key, read, outside_app_context=None):
    """The configuration document, cached per app context and setting generation.

    ``read()`` loads and normalizes the document. Outside an app context
    ``outside_app_context()`` supplies the result when given, otherwise
    ``read()`` is used directly. The cached document is copied so callers
    cannot mutate it in place.
    """
    from flask import g, has_app_context

    if not has_app_context():
        if outside_app_context is not None:
            return outside_app_context()
        return read()
    from src.models import system

    generation = system._SYSTEM_SETTING_CACHE_GENERATION
    cached = g.get(cache_key)
    if cached is None or cached[0] != generation:
        cached = (generation, read())
        setattr(g, cache_key, cached)
    return copy.deepcopy(cached[1])
