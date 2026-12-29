"""
API Token management routes.

This blueprint handles creating, listing, and revoking API tokens
for user authentication.
"""

import json
import os
import secrets
from datetime import datetime, timedelta
from flask import Blueprint, jsonify
from flask_login import login_required, current_user

from src.database import db
from src.models import APIToken
from src.utils.token_auth import hash_token
from src.utils.request_body import is_int, json_object_body
from src.utils.localization import api_error, translate

# Create blueprint
tokens_bp = Blueprint('tokens', __name__, url_prefix='/api/tokens')

# A token may expire after at most 100 years, so the expiry date cannot
# overflow. Shared by Account settings, the SSO token exchange and native login.
TOKEN_MAX_EXPIRES_IN_DAYS = 36500


def is_valid_token_expires_in_days(value):
    """Whether value is a whole number of days from 0 to the lifetime limit."""
    return is_int(value) and 0 <= value <= TOKEN_MAX_EXPIRES_IN_DAYS


# Active tokens an account may hold (#484); 0 means no limit. Tokens an
# account already holds above the limit stay valid.
try:
    API_MAX_TOKENS_PER_USER = max(0, int(os.environ.get('API_MAX_TOKENS_PER_USER', '10')))
except ValueError:
    API_MAX_TOKENS_PER_USER = 10

# Extensions (injected after app initialization)
bcrypt = None
csrf = None
limiter = None


def init_tokens_helpers(_bcrypt, _csrf, _limiter):
    """Initialize extensions after app creation."""
    global bcrypt, csrf, limiter
    bcrypt = _bcrypt
    csrf = _csrf
    limiter = _limiter


from src.utils.rate_limit import make_rate_limit as _make_rate_limit

rate_limit = _make_rate_limit(lambda: limiter)


TOKEN_NAME_MAX_LENGTH = 100


def _token_name_error(value):
    """The 400 answer for a token name that is not a string or too long, else None."""
    if value is None:
        return None
    if not isinstance(value, str):
        return jsonify(api_error('field_must_be_string', field='name')), 400
    if len(value) > TOKEN_NAME_MAX_LENGTH:
        return jsonify(api_error('token_name_too_long', max=TOKEN_NAME_MAX_LENGTH)), 400
    return None


def generate_token():
    """
    Generate a secure random API token.

    Returns:
        str: A cryptographically secure random token
    """
    return secrets.token_urlsafe(32)


@tokens_bp.route('', methods=['GET'])
@login_required
def list_tokens():
    """
    List all API tokens for the current user.

    Returns:
        JSON: List of token objects (without the actual token values)
    """
    tokens = APIToken.query.filter_by(user_id=current_user.id).all()
    return jsonify({
        'tokens': [token.to_dict() for token in tokens]
    })


@tokens_bp.route('', methods=['POST'])
@login_required
@rate_limit("10 per hour")
def create_token():
    """
    Create a new API token for the current user.

    Request JSON:
        name (str, optional): A friendly name for the token
        expires_in_days (int, optional): Number of days until expiration (0 = no expiration)
        default_tag_ids (list, optional): Tags of every upload made with the token, in order
        default_folder_id (int, optional): Folder of uploads made with the token that name none

    Returns:
        JSON: The new token object including the plaintext token (shown only once)
    """
    # Every field is optional, so no body is a token with the defaults;
    # a body that is present is an object (#687)
    data, body_error = json_object_body(optional=True)
    if body_error:
        return body_error

    # Validate input: name is a string of at most 100 characters (the
    # column), expires_in_days a whole number of at most 100 years, so the
    # expiry date cannot overflow
    name = data.get('name', 'Unnamed Token')
    if name is None:
        name = 'Unnamed Token'
    name_error = _token_name_error(name)
    if name_error:
        return name_error
    expires_in_days = data.get('expires_in_days', 0)

    # Validate expiration
    if not is_valid_token_expires_in_days(expires_in_days):
        return jsonify(api_error('invalid_expires_in_days')), 400

    # Scopes (mailr spec G1). Absent = a full token, as before scopes existed.
    scopes_value = None
    if 'scopes' in data:
        from src.models.api_token import parse_scopes
        scopes_value, error = parse_scopes(data.get('scopes'))
        if error:
            return jsonify({'error': error, 'code': 'invalid_parameter'}), 400

    refusal = _calling_token_refusal(scopes_value, expires_in_days) or _explicit_scope_refusal(scopes_value)
    if refusal:
        return refusal

    return issue_token(current_user.id, name, expires_in_days, scopes_value, defaults=data)


def _calling_token_refusal(scopes_value, expires_in_days):
    """The 403 answer for a request that is authenticated by an API token and
    asks for a token with more access than that token has, or None.

    A token with a scope list can create tokens with scopes from that list
    only, and a request without scopes (full access) is refused for it. A
    token that expires cannot create a token that expires later. A browser
    session and a full-access token without an expiry have no ceiling here.
    An SSO access token has the scope ceiling only: its short life is not a
    limit for the tokens of its user (see POST /api/v1/tokens/exchange).
    """
    from src.utils.token_auth import current_api_token, is_sso_token
    caller = current_api_token()
    if caller is None:
        return None
    ceiling = caller.scope_set
    if ceiling is not None:
        requested = None if scopes_value is None else frozenset(json.loads(scopes_value))
        if requested is None or not requested <= ceiling:
            allowed = sorted(ceiling)
            body = api_error('token_scopes_exceed_token', allowed=', '.join(allowed))
            body['allowed_scopes'] = allowed
            return jsonify(body), 403
    if not is_sso_token(caller) and caller.expires_at is not None:
        if expires_in_days <= 0 or datetime.utcnow() + timedelta(days=expires_in_days) > caller.expires_at:
            return jsonify(api_error('token_expiry_exceeds_token')), 403
    return None


def _explicit_scope_refusal(scopes_value):
    """The 403 answer for a new token that may not have the voice scope, or None.

    The scope (#705) is given in Account settings only: a request that is
    itself authenticated by an API token is refused, so a full-access token
    cannot make a token with more access than it has. The server setting and
    the permission of the account are checked here and on every use.
    """
    from src.services import voice_identify
    if scopes_value is None or voice_identify.SCOPE not in json.loads(scopes_value):
        return None
    from src.utils.token_auth import is_token_request
    if is_token_request():
        return jsonify(api_error('voice_scope_session_only')), 403
    try:
        voice_identify.check_feature(current_user)
    except voice_identify.VoiceIdentifyRefused as e:
        return jsonify(api_error(e.code, **e.params)), e.status
    return None


def _store_upload_defaults(api_token, data):
    """Store the default tags and folder that a request body names, or return
    the 400 answer for a value that is refused."""
    from src.services.upload_labels import MAX_DEFAULT_TAGS, set_defaults
    error = set_defaults(api_token, current_user, data)
    if error is None:
        return None
    db.session.rollback()
    return jsonify(api_error(error, max=MAX_DEFAULT_TAGS)), 400


def issue_token(user_id, name, expires_in_days, scopes_value, sso_client_id=None, defaults=None):
    """Create a token for a user, within the per-account cap (#484).

    Shared by Account settings and the SSO token exchange
    (POST /api/v1/tokens/exchange). Returns (response, status); the response
    holds the plaintext token, the only time it is shown. defaults: a request
    body of the signed-in user with default_tag_ids and default_folder_id.
    """
    if API_MAX_TOKENS_PER_USER:
        now = datetime.utcnow()
        active = (APIToken.query.filter_by(user_id=user_id, revoked=False)
                  .filter(db.or_(APIToken.expires_at.is_(None), APIToken.expires_at > now))
                  .count())
        if active >= API_MAX_TOKENS_PER_USER:
            return jsonify({
                'error': translate('server.apiError.token_limit_reached', max=API_MAX_TOKENS_PER_USER),
                'code': 'token_limit_reached',
                'max_tokens': API_MAX_TOKENS_PER_USER,
                'active_tokens': active,
            }), 409

    # Generate the token
    plaintext_token = generate_token()
    token_hash = hash_token(plaintext_token)

    # Calculate expiration date
    expires_at = None
    if expires_in_days > 0:
        expires_at = datetime.utcnow() + timedelta(days=expires_in_days)

    # Create the token record
    api_token = APIToken(
        user_id=user_id,
        token_hash=token_hash,
        name=name,
        expires_at=expires_at,
        scopes=scopes_value,
        sso_client_id=sso_client_id,
    )

    db.session.add(api_token)
    db.session.flush()
    refusal = _store_upload_defaults(api_token, defaults) if defaults else None
    if refusal:
        return refusal
    # The id and the scopes; never the name, which the user types.
    from src.services import audit
    audit.record_in_tx('token.created', target_user_id=user_id, details={
        'token_id': api_token.id, 'scopes': api_token.scope_list,
        'expires': expires_at is not None, 'sso_client_id': sso_client_id,
        **({'upload_defaults': True} if api_token.default_tag_rows or api_token.default_folder else {})})
    db.session.commit()

    # Return the token data INCLUDING the plaintext token
    # This is the only time the plaintext token will be shown
    response = api_token.to_dict()
    response['token'] = plaintext_token

    return jsonify(response), 201


@tokens_bp.route('/<int:token_id>', methods=['DELETE'])
@login_required
@rate_limit("20 per hour")
def revoke_token(token_id):
    """
    Revoke (delete) an API token.

    Args:
        token_id (int): The ID of the token to revoke

    Returns:
        JSON: Success message
    """
    # Find the token
    api_token = APIToken.query.filter_by(
        id=token_id,
        user_id=current_user.id
    ).first()

    if not api_token:
        return jsonify(api_error('token_not_found')), 404

    # Delete the token
    from src.services import audit
    audit.record_in_tx('token.revoked', details={'token_id': api_token.id})
    db.session.delete(api_token)
    db.session.commit()

    return jsonify({'message': translate('server.apiMessage.tokenRevoked')}), 200


@tokens_bp.route('/<int:token_id>', methods=['PATCH'])
@login_required
@rate_limit("20 per hour")
def update_token(token_id):
    """
    Update the name, the scopes (narrower only) and the upload defaults of a token.

    Args:
        token_id (int): The ID of the token to update

    Request JSON:
        name (str, optional): The new name for the token
        scopes (list, optional): Fewer scopes than the token has
        default_tag_ids (list, optional): Tags of every upload made with the token
        default_folder_id (int or null, optional): Folder of uploads that name none

    Returns:
        JSON: Updated token object
    """
    # Find the token
    api_token = APIToken.query.filter_by(
        id=token_id,
        user_id=current_user.id
    ).first()

    if not api_token:
        return jsonify(api_error('token_not_found')), 404

    data, body_error = json_object_body(optional=True)

    if body_error:

        return body_error
    new_name = data.get('name')
    name_error = _token_name_error(new_name)
    if name_error:
        return name_error
    usable_name = new_name if isinstance(new_name, str) and new_name.strip() else None
    sets_defaults = 'default_tag_ids' in data or 'default_folder_id' in data
    if 'scopes' not in data and not usable_name and not sets_defaults:
        return jsonify(api_error('name_required')), 400

    # Scopes can only be narrowed (mailr spec G1): a wider set needs a new
    # token, so a stolen session cannot silently widen an integration token.
    if 'scopes' in data:
        from src.models.api_token import parse_scopes
        new_value, error = parse_scopes(data.get('scopes'))
        if error:
            return jsonify({'error': error, 'code': 'invalid_parameter'}), 400
        current = api_token.scope_set
        new = None if new_value is None else frozenset(json.loads(new_value))
        widening = (new is None and current is not None) or (current is not None and not new <= current)
        if widening:
            return jsonify({'error': translate('server.apiError.scope_narrow_only'),
                            'code': 'invalid_parameter'}), 400
        # A full token does not include the scopes in EXPLICIT_SCOPES (#705),
        # so a list that names one is more access for it, not less.
        from src.models.api_token import EXPLICIT_SCOPES
        if new is not None and (new & EXPLICIT_SCOPES) - (current or frozenset()):
            return jsonify({'error': translate('server.apiError.scope_narrow_only'),
                            'code': 'invalid_parameter'}), 400
        api_token.scopes = new_value

    if sets_defaults:
        refusal = _store_upload_defaults(api_token, data)
        if refusal:
            return refusal
    if usable_name:
        api_token.name = usable_name
    from src.services import audit
    audit.record_in_tx('token.changed', details={
        'token_id': api_token.id, 'scopes': api_token.scope_list if 'scopes' in data else None,
        **({'upload_defaults': True} if sets_defaults else {})})
    db.session.commit()

    return jsonify(api_token.to_dict()), 200
