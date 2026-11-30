"""
Sharing models for public and internal recording shares.

This module defines models for sharing recordings both publicly (via links)
and internally (between users).
"""

import secrets
from datetime import datetime
from src.database import db


# Get sharing configuration from environment


class Share(db.Model):
    """Public sharing via shareable links."""

    id = db.Column(db.Integer, primary_key=True)
    public_id = db.Column(db.String(32), unique=True, nullable=False, default=lambda: secrets.token_urlsafe(16))
    recording_id = db.Column(db.Integer, db.ForeignKey('recording.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    share_summary = db.Column(db.Boolean, default=True)
    share_notes = db.Column(db.Boolean, default=True)
    # After this time the public link answers 404 (API v1 expires_in_days).
    expires_at = db.Column(db.DateTime, nullable=True)

    user = db.relationship('User', backref=db.backref('shares', lazy=True, cascade='all, delete-orphan'))
    recording = db.relationship('Recording', backref=db.backref('shares', lazy=True, cascade='all, delete-orphan'))

    # The recording lists count links by recording and the Shared
    # Transcripts list reads them by user (D#483)
    __table_args__ = (
        db.Index('ix_share_recording_id', 'recording_id'),
        db.Index('ix_share_user_id', 'user_id'),
    )

    def to_dict(self, sharing_enabled=None):
        """Convert model to dictionary representation.

        A list passes sharing_enabled so the setting is read once for all rows.
        """
        return {
            'id': self.id,
            'public_id': self.public_id,
            'recording_id': self.recording_id,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'share_summary': self.share_summary,
            'share_notes': self.share_notes,
            'recording_title': self.recording.title if self.recording else "N/A",
            'audio_available': self.recording.audio_deleted_at is None if self.recording else True,
            'expires_at': self.expires_at.isoformat() if self.expires_at else None,
            # False while the link answers 404: public sharing is off, the
            # owner lost the permission to share publicly, or it expired.
            'active': self._is_active(sharing_enabled),
        }

    def _is_active(self, sharing_enabled=None):
        from src.services.public_shares import link_is_active
        return link_is_active(self, sharing_enabled)


class InternalShare(db.Model):
    """Tracks internal sharing of recordings between users (independent of teams)."""

    __tablename__ = 'internal_share'

    id = db.Column(db.Integer, primary_key=True)
    recording_id = db.Column(db.Integer, db.ForeignKey('recording.id', ondelete='CASCADE'), nullable=False)
    owner_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)  # User who shared
    shared_with_user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)  # User it was shared with

    # Permissions
    can_edit = db.Column(db.Boolean, default=False)  # Can edit notes/metadata
    can_reshare = db.Column(db.Boolean, default=False)  # Can share with others

    # Source tracking for share cleanup
    source_type = db.Column(db.String(20), default='manual')  # 'manual', 'group_tag', or 'group_folder'
    source_tag_id = db.Column(db.Integer, db.ForeignKey('tag.id', ondelete='SET NULL'), nullable=True)
    # The group folder that auto-shared this recording (when source_type='group_folder').
    # Lets a recipient be shown only the share-reason folder, not the owner's other metadata (#314).
    source_folder_id = db.Column(db.Integer, db.ForeignKey('folder.id', ondelete='SET NULL'), nullable=True)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationship for source tag
    source_tag = db.relationship('Tag', foreign_keys=[source_tag_id], backref=db.backref('created_shares', lazy=True))

    # Relationships
    recording = db.relationship('Recording', backref=db.backref('internal_shares', lazy=True, cascade='all, delete-orphan'))
    owner = db.relationship('User', foreign_keys=[owner_id], backref=db.backref('shared_recordings', lazy=True, cascade='all, delete'))
    shared_with = db.relationship('User', foreign_keys=[shared_with_user_id], backref=db.backref('received_shares', lazy=True, cascade='all, delete'))

    # Unique constraint: can't share same recording with same user twice.
    # The recording lists find a user's shares by recipient and the Shared
    # Transcripts list by owner (D#483).
    __table_args__ = (
        db.UniqueConstraint('recording_id', 'shared_with_user_id', name='unique_recording_share'),
        db.Index('ix_internal_share_shared_with_user_id', 'shared_with_user_id'),
        db.Index('ix_internal_share_owner_id', 'owner_id'),
    )

    def to_dict(self):
        """Convert model to dictionary representation."""
        return {
            'id': self.id,
            'recording_id': self.recording_id,
            'owner_id': self.owner_id,
            'owner_username': self.owner.username if _self.SHOW_USERNAMES_IN_UI else None,
            'user_id': self.shared_with_user_id,  # For frontend compatibility
            'username': self.shared_with.username,  # Always include username
            'can_edit': self.can_edit,
            'can_reshare': self.can_reshare,
            'source_type': self.source_type,
            'source_tag_id': self.source_tag_id,
            'created_at': self.created_at.isoformat() if self.created_at else None
        }

    @staticmethod
    def get_user_max_permissions(recording, user):
        """
        Get the maximum permissions a user can grant for a recording.

        Args:
            recording: Recording object
            user: User object attempting to share

        Returns:
            Dict with 'can_edit' and 'can_reshare' boolean flags
        """
        # Owner has unlimited permissions
        if recording.user_id == user.id:
            return {'can_edit': True, 'can_reshare': True}

        # Get user's share for this recording
        user_share = InternalShare.query.filter_by(
            recording_id=recording.id,
            shared_with_user_id=user.id
        ).first()

        if not user_share:
            # User has no access
            return {'can_edit': False, 'can_reshare': False}

        # User can only grant what they have
        return {
            'can_edit': user_share.can_edit,
            'can_reshare': user_share.can_reshare
        }

    @staticmethod
    def validate_reshare_permissions(recording, grantor_user, requested_permissions):
        """
        Validate that a user can grant the requested permissions.

        Args:
            recording: Recording object being shared
            grantor_user: User attempting to share (current_user)
            requested_permissions: Dict with 'can_edit' and 'can_reshare' flags

        Returns:
            Tuple of (is_valid: bool, error code: str or None); the code is a
            server.apiError key (#477)
        """
        # Owner can grant anything
        if recording.user_id == grantor_user.id:
            return True, None

        # Get grantor's permissions
        max_permissions = InternalShare.get_user_max_permissions(recording, grantor_user)

        # Validate edit permission
        if requested_permissions.get('can_edit', False) and not max_permissions['can_edit']:
            return False, 'reshare_edit_not_permitted'

        # Validate reshare permission
        if requested_permissions.get('can_reshare', False) and not max_permissions['can_reshare']:
            return False, 'reshare_reshare_not_permitted'

        return True, None

    @staticmethod
    def find_downstream_shares(recording_id, user_id):
        """
        Find every share of a recording that reaches people through a user:
        the shares the user created, the shares their recipients created, and
        so on down the whole reshare chain (#740). Used for cascade revocation.

        A user receives a recording through at most one share (the unique
        constraint above), so once that share is revoked nobody further down
        the chain keeps another path to the recording. The recording owner is
        never followed: the owner keeps access without a share.

        Args:
            recording_id: ID of the recording
            user_id: ID of the user losing access

        Returns:
            List of InternalShare objects, nearest first
        """
        from src.models.recording import Recording
        recording_owner_id = db.session.query(Recording.user_id).filter(
            Recording.id == recording_id).scalar()
        found = []
        seen_users = {user_id, recording_owner_id}
        frontier = [user_id]
        while frontier:
            level = InternalShare.query.filter(
                InternalShare.recording_id == recording_id,
                InternalShare.owner_id.in_(frontier),
            ).order_by(InternalShare.id).all()
            frontier = []
            for share in level:
                found.append(share)
                if share.shared_with_user_id not in seen_users:
                    seen_users.add(share.shared_with_user_id)
                    frontier.append(share.shared_with_user_id)
        return found


class SharedRecordingState(db.Model):
    """Tracks per-user state for shared recordings (notes, highlights, etc)."""

    __tablename__ = 'shared_recording_state'

    id = db.Column(db.Integer, primary_key=True)
    recording_id = db.Column(db.Integer, db.ForeignKey('recording.id', ondelete='CASCADE'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False)

    # User-specific state
    personal_notes = db.Column(db.Text, nullable=True)  # Private notes only this user can see
    is_inbox = db.Column(db.Boolean, default=True)  # User's personal inbox status
    is_highlighted = db.Column(db.Boolean, default=False)  # User's personal highlight/favorite status
    is_archived = db.Column(db.Boolean, default=False)  # User's personal archive status (#394)
    last_viewed = db.Column(db.DateTime, default=datetime.utcnow)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    recording = db.relationship('Recording', backref=db.backref('user_states', lazy=True, cascade='all, delete-orphan'))
    user = db.relationship('User', backref=db.backref('recording_states', lazy=True, cascade='all, delete-orphan'))

    # Unique constraint: one state per user per recording. The starred and
    # inbox filters of the recording list read a user's states (D#483).
    __table_args__ = (
        db.UniqueConstraint('recording_id', 'user_id', name='unique_user_recording_state'),
        db.Index('ix_shared_recording_state_user_id', 'user_id'),
    )

    def to_dict(self):
        """Convert model to dictionary representation."""
        return {
            'id': self.id,
            'recording_id': self.recording_id,
            'user_id': self.user_id,
            'personal_notes': self.personal_notes,
            'is_inbox': self.is_inbox,
            'is_highlighted': self.is_highlighted,
            'last_viewed': self.last_viewed.isoformat() if self.last_viewed else None,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None
        }


# Hot-applied System Settings (high priority) with environment fallback.
from src.utils.system_settings import apply_hot_settings
_SYSTEM_SETTING_MAP = {
    "SHOW_USERNAMES_IN_UI": ('show_usernames_in_ui', 'SHOW_USERNAMES_IN_UI', False),
}
_self, __getattr__ = apply_hot_settings(__name__, _SYSTEM_SETTING_MAP)
