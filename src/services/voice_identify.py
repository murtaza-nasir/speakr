"""Voice identification for API clients (#705): the one owner of its rules.

``POST /api/v1/speakers/identify`` takes voice embeddings that a client
computed itself and answers, per embedding, with the saved speaker whose voice
profile matches. The profiles stay on the server: no route returns a voice
embedding. The rules held here:

- Who may call it: an API token that names the ``voice`` scope. A full-access
  token does not include that scope, a browser session cannot call the route,
  and an SSO access token never has the scope. The scope is given to a new
  token only, in Account settings, never by a request that is itself
  authenticated by a token.
- Off by default twice: the server setting ``enable_voice_identify`` and the
  permission ``can_use_voice_identify`` of the account. Both are read on
  every request, so turning either off stops tokens that already exist.
- Transport: https, or a client on the server itself (a loopback address).
- The request: at most MAX_EMBEDDINGS embeddings. They are compared, never
  stored and never logged; an error message never quotes a value or a key.
- The space: embeddings are compared within the embedding space of the
  transcription backend in use (src/services/voice_profiles.py). An embedding
  of another dimension, or a request that names another space, is refused
  with ``409 voice_space_mismatch`` and nothing is compared.
- The answer: for each key at most one speaker of the token's owner, the best
  match at or above ``suggestion_threshold()``, as ``{speaker_id, name}``.
  The similarity is not returned.
- The matching itself is ``find_matching_speakers``, which the speaker
  suggestions use too.
"""

import ipaddress
import math

from flask import request

from src.database import db
from src.utils import system_settings
from src.utils.request_body import DB_INT_MAX, is_db_id, is_int

SCOPE = 'voice'
MAX_EMBEDDINGS = 16
MAX_KEY_CHARS = 64
MAX_DIMENSION = 4096

# Headers a reverse proxy adds. When they arrive on a request whose forwarded
# headers are not trusted (src/utils/proxy.py), the address of the client is
# not known, so the request is not taken for a local one.
_FORWARDING_HEADERS = ('X-Forwarded-For', 'X-Forwarded-Proto', 'X-Forwarded-Host', 'Forwarded', 'X-Real-IP')


class VoiceIdentifyRefused(Exception):
    """A refusal: an api_error code with its status and parameters."""

    def __init__(self, code, status=400, **params):
        super().__init__(code)
        self.code = code
        self.status = status
        self.params = params


# --- Who may use it ----------------------------------------------------------

def server_enabled():
    """enable_voice_identify (ENABLE_VOICE_IDENTIFY); off unless turned on."""
    return bool(system_settings.get('enable_voice_identify'))


def user_allowed(user):
    return bool(user is not None and getattr(user, 'can_use_voice_identify', False))


def available_for(user):
    """True when the server setting is on and the account has the permission."""
    return server_enabled() and user_allowed(user)


def token_has_scope(api_token):
    """True for an API token row that names the voice scope. A full-access
    token (no scope list), an SSO access token and no token at all are False."""
    if api_token is None or getattr(api_token, 'is_sso', False):
        return False
    scopes = api_token.scope_set
    return scopes is not None and SCOPE in scopes


def check_feature(user):
    """Raise unless the server setting is on and the account has the permission."""
    if not server_enabled():
        raise VoiceIdentifyRefused('voice_identify_disabled', 403)
    if not user_allowed(user):
        raise VoiceIdentifyRefused('voice_identify_not_permitted', 403)


def transport_allowed():
    """True over https, and for a client on the server itself.

    request.is_secure and request.remote_addr follow the forwarded headers of
    a trusted reverse proxy (TRUSTED_PROXY_HOPS, TRUSTED_PROXIES). A plain-http
    request from a loopback address that has forwarding headers which were not
    trusted came through a proxy from an address that is not known: refused.
    """
    if request.is_secure:
        return True
    if 'werkzeug.proxy_fix.orig' not in request.environ and \
            any(request.headers.get(name) for name in _FORWARDING_HEADERS):
        return False
    try:
        address = ipaddress.ip_address((request.remote_addr or '').split('%', 1)[0])
    except ValueError:
        return False
    if address.version == 6 and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_loopback


def check_access(user, api_token):
    """Raise unless this request may identify voices."""
    if not token_has_scope(api_token):
        raise VoiceIdentifyRefused('voice_token_required', 403)
    if not transport_allowed():
        raise VoiceIdentifyRefused('voice_https_required', 403)
    check_feature(user)


# --- The request -------------------------------------------------------------

def _vector(value):
    """The embedding as a list of finite numbers, or None."""
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_DIMENSION:
        return None
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
            return None
    if not any(value):
        return None
    return value


def parse_request(data):
    """(embeddings, dimension, space_id) of a request body, or a 400 refusal.

    embeddings maps each client key to a list of finite numbers. dimension
    and space_id are None when the client sent neither.
    """
    embeddings = data.get('embeddings')
    if not isinstance(embeddings, dict) or not embeddings:
        raise VoiceIdentifyRefused('voice_embeddings_required', 400)
    if len(embeddings) > MAX_EMBEDDINGS:
        raise VoiceIdentifyRefused('voice_too_many_embeddings', 400, max=MAX_EMBEDDINGS)
    vectors = {}
    for key, value in embeddings.items():
        vector = _vector(value)
        if not isinstance(key, str) or not key or len(key) > MAX_KEY_CHARS or vector is None:
            raise VoiceIdentifyRefused('voice_embedding_invalid', 400, max_key=MAX_KEY_CHARS,
                                       max_dimension=MAX_DIMENSION)
        vectors[key] = vector
    dimension = data.get('dimension')
    if dimension is not None and (not is_int(dimension) or not 1 <= dimension <= MAX_DIMENSION):
        raise VoiceIdentifyRefused('field_out_of_range', 400, field='dimension', min=1, max=MAX_DIMENSION)
    space_id = data.get('space_id')
    if space_id is not None and (not is_db_id(space_id) or space_id < 1):
        raise VoiceIdentifyRefused('field_out_of_range', 400, field='space_id', min=1, max=DB_INT_MAX)
    return vectors, dimension, space_id


# --- Matching ----------------------------------------------------------------

def _space():
    """(current space id, effective space id, its dimension or None)."""
    from src.models import VoiceEmbeddingSpace
    from src.services import voice_profiles
    current = voice_profiles.current_space_id()
    target = voice_profiles.effective_space(current)
    row = db.session.get(VoiceEmbeddingSpace, target) if target is not None else None
    return current, target, (row.dimension if row is not None else None)


def identify(user_id, vectors, dimension=None, space_id=None):
    """The answer body for the embeddings of one request.

    Raises VoiceIdentifyRefused('voice_space_mismatch', 409) before anything
    is compared when an embedding cannot belong to the space in use.
    """
    from src.services import voice_profiles
    from src.services.speaker_embedding_matcher import find_matching_speakers

    current, target, expected = _space()
    sizes = {len(vector) for vector in vectors.values()}
    size = next(iter(sizes))
    mismatch = len(sizes) > 1
    mismatch = mismatch or (space_id is not None and space_id != target)
    mismatch = mismatch or (dimension is not None and dimension != size)
    if expected is not None:
        mismatch = mismatch or size != expected
    elif not mismatch:
        # No space is registered (the backend was never probed): the
        # dimensions of the owner's own profiles decide.
        stored = voice_profiles.profile_dimensions(user_id, current)
        mismatch = bool(stored) and size not in stored
    if mismatch:
        raise VoiceIdentifyRefused('voice_space_mismatch', 409)

    threshold = voice_profiles.suggestion_threshold(current)
    matches = {}
    for key, vector in vectors.items():
        found = find_matching_speakers(vector, user_id, threshold=threshold, space_id=current)
        best = found[0] if found else None
        matches[key] = {'speaker_id': best['speaker_id'], 'name': best['name']} if best else None
    return {'space_id': target, 'dimension': size, 'matches': matches}
