"""
API Token database model.

This module defines the APIToken model for managing user API tokens
that allow authentication via Bearer tokens for automation tools.
"""

import json
from datetime import datetime
from src.database import db

# Scopes a token can carry (mailr spec section 3). A token with scopes NULL is a
# full token: every route, as before scopes existed. 'account' covers account
# settings and is separate from 'write' (decision 2026-10-02).
TOKEN_SCOPES = ('read', 'write', 'upload', 'process', 'share', 'delete', 'webhooks', 'account', 'voice')
FULL_SCOPE = 'full'
# Scopes that a token has only when its scope list names them (#705). A full
# token (scopes NULL) does not include them, so no token made before they
# existed gains them, and an SSO access token never has them. 'voice' is
# voice identification (src/services/voice_identify.py).
EXPLICIT_SCOPES = frozenset({'voice'})


def parse_scopes(value):
    """Validate a requested scope list. Returns (stored_value, error).

    stored_value is None for full access, else a JSON list. error is a message
    for a 400 answer in the interface language (#477), or None.
    """
    from src.utils.localization import translate
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        return None, translate('server.apiError.invalid_scopes_list')
    requested = {v.strip() for v in value}
    if FULL_SCOPE in requested:
        if len(requested) > 1:
            return None, translate('server.apiError.full_scope_not_combinable')
        return None, None
    unknown = sorted(requested - set(TOKEN_SCOPES))
    if unknown:
        return None, translate('server.apiError.unknown_scopes', scopes=', '.join(unknown),
                               allowed=', '.join(TOKEN_SCOPES))
    return json.dumps(sorted(requested)), None


class APITokenTag(db.Model):
    """A default tag of an API token: every upload made with the token gets it."""

    __tablename__ = 'api_token_tag'

    token_id = db.Column(db.Integer, db.ForeignKey('api_token.id', ondelete='CASCADE'), primary_key=True)
    tag_id = db.Column(db.Integer, db.ForeignKey('tag.id', ondelete='CASCADE'), primary_key=True)
    order = db.Column(db.Integer, nullable=False, default=0)

    __table_args__ = (db.Index('ix_api_token_tag_tag_id', 'tag_id'),)

    # Deleting the tag deletes the row. SQLite gives the id of a deleted tag
    # to a later one, which must not become a default of the token.
    tag = db.relationship('Tag', backref=db.backref('token_defaults', cascade='all, delete-orphan'))


class APIToken(db.Model):
    """API Token model for token-based authentication."""

    __tablename__ = 'api_token'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    token_hash = db.Column(db.String(64), unique=True, nullable=False, index=True)
    name = db.Column(db.String(100), nullable=True)  # User-friendly label (e.g., "n8n", "CLI")
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    last_used_at = db.Column(db.DateTime, nullable=True)
    expires_at = db.Column(db.DateTime, nullable=True)
    revoked = db.Column(db.Boolean, default=False, nullable=False, index=True)
    # JSON list of scopes; NULL = full access (every token created before scopes).
    scopes = db.Column(db.Text, nullable=True)
    # OIDC client ID of the app that created the token through
    # POST /api/v1/tokens/exchange; NULL for a token made in Account settings.
    sso_client_id = db.Column(db.String(255), nullable=True)
    # The folder of uploads made with the token that name none (src/services/upload_labels.py).
    default_folder_id = db.Column(db.Integer, db.ForeignKey('folder.id', ondelete='SET NULL'), nullable=True)

    # Relationship to User
    user = db.relationship('User', backref=db.backref('api_tokens', lazy=True, cascade='all, delete-orphan'))
    # Deleting the folder clears default_folder_id
    default_folder = db.relationship('Folder', backref=db.backref('default_of_tokens', lazy=True))
    default_tag_rows = db.relationship('APITokenTag', order_by='APITokenTag.order', cascade='all, delete-orphan',
                                       backref='token')

    @property
    def default_tags(self):
        """The default tags in the order in which they are applied. A row
        without its tag (deleted by an older version, for example) is skipped."""
        return [row.tag for row in self.default_tag_rows if row.tag is not None]

    def set_default_tags(self, tags):
        """Replace the default tags (no commit)."""
        rows = {row.tag_id: row for row in self.default_tag_rows}
        kept = []
        for order, tag in enumerate(tags):
            row = rows.get(tag.id) or APITokenTag(tag=tag)
            row.order = order
            kept.append(row)
        self.default_tag_rows = kept

    def __repr__(self):
        return f"APIToken(name='{self.name}', user_id={self.user_id}, revoked={self.revoked})"

    def to_dict(self):
        """Convert token to dictionary for API responses."""
        from src.services.upload_labels import describe
        return {
            'id': self.id,
            'name': self.name,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'last_used_at': self.last_used_at.isoformat() if self.last_used_at else None,
            'expires_at': self.expires_at.isoformat() if self.expires_at else None,
            'revoked': self.revoked,
            'scopes': self.scope_list,
            'sso_client_id': self.sso_client_id,
            'sso_client_name': self._sso_client_name(),
            **describe(self),
        }

    def _sso_client_name(self):
        """The display name of the SSO client from SSO_API_CLIENT_NAMES, or None."""
        if not self.sso_client_id:
            return None
        from src.auth.sso_access_tokens import client_name
        return client_name(self.sso_client_id)

    @property
    def scope_set(self):
        """None for a full token, else the frozenset of its scopes."""
        if self.scopes is None:
            return None
        try:
            return frozenset(json.loads(self.scopes))
        except (TypeError, ValueError):
            return frozenset()

    @property
    def scope_list(self):
        """Scopes for API responses: ['full'] for a full token."""
        scopes = self.scope_set
        return [FULL_SCOPE] if scopes is None else sorted(scopes)

    def is_expired(self):
        """Check if token has expired."""
        if not self.expires_at:
            return False
        return self.expires_at < datetime.utcnow()

    def is_valid(self):
        """Check if token is valid (not revoked and not expired)."""
        return not self.revoked and not self.is_expired()
