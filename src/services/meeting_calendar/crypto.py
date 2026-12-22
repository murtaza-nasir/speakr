"""Encryption of the calendar tokens stored in the database.

Tokens are encrypted with Fernet (AES-128-CBC with HMAC-SHA256) under a key
derived from the application's SECRET_KEY with HKDF, so a copy of the
database alone does not give access to anyone's calendar. A token that no
longer decrypts (SECRET_KEY changed) reads as None: the connection then
needs to be made again, and nothing else breaks.
"""

import base64

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from flask import current_app

_INFO = b'speakr meeting calendar tokens v1'


def _fernet(secret_key=None):
    secret = secret_key if secret_key is not None else current_app.config.get('SECRET_KEY')
    if not secret:
        raise RuntimeError('SECRET_KEY is not set')
    if isinstance(secret, str):
        secret = secret.encode('utf-8')
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_INFO).derive(secret)
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(value, secret_key=None):
    """The encrypted form of value (a str), or None for an empty value."""
    if not value:
        return None
    return _fernet(secret_key).encrypt(value.encode('utf-8')).decode('ascii')


def decrypt(value, secret_key=None):
    """The plain value, or None when it is empty or does not decrypt with this key."""
    if not value:
        return None
    try:
        return _fernet(secret_key).decrypt(value.encode('ascii')).decode('utf-8')
    except (InvalidToken, ValueError, UnicodeError):
        return None
