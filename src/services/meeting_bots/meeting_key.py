"""The key of a meeting: what two requests for the same meeting have in common.

A meeting link can hold a passcode and is not kept after the meeting, so
the meeting is stored as a keyed hash of its identity (platforms.py). The
hash key is derived from the application's SECRET_KEY: a copy of the database
alone does not tell which meeting a row belongs to, although a meeting number
has only ten digits. After a change of SECRET_KEY the bots that are in a meeting
at that moment are no longer recognized; nothing else depends on the key.
"""

import hashlib
import hmac

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from flask import current_app

from src.services.meeting_bots.platforms import meeting_identity

_INFO = b'speakr meeting key v1'


def meeting_key(url, secret_key=None):
    """The key of the meeting of an accepted link (64 hexadecimal characters).
    Raises MeetingUrlError for a link that is not accepted."""
    identity = meeting_identity(url)
    secret = secret_key if secret_key is not None else current_app.config.get('SECRET_KEY')
    if not secret:
        raise RuntimeError('SECRET_KEY is not set')
    if isinstance(secret, str):
        secret = secret.encode('utf-8')
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_INFO).derive(secret)
    return hmac.new(key, identity.encode('utf-8'), hashlib.sha256).hexdigest()
