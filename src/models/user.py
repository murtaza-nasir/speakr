"""
User and Speaker database models.

This module defines the User model for authentication and user profiles,
and the Speaker model for tracking speaker profiles used in diarization.
"""

import secrets
from datetime import datetime
from flask_login import UserMixin
from src.database import db



def _current_release_key():
    from src.config.version import release_key
    return release_key()


def _first_session_version():
    """The session version of a new account: a random one.

    SQLite gives the id of a deleted account to the next new account. A
    browser that still holds the sign-in of the deleted account must not be
    signed in to the new one, so its version may not be the usual first one.
    """
    return secrets.randbelow(2 ** 30) + 1


class User(db.Model, UserMixin):
    """User model for authentication and profile management."""

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(20), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password = db.Column(db.String(60), nullable=True)
    sso_provider = db.Column(db.String(100), nullable=True)
    sso_subject = db.Column(db.String(255), unique=True, nullable=True)
    # "<tid>:<oid>" from the ID token of the SSO sign-in, when the provider
    # sends both claims (Microsoft Entra ID). Matched for SSO access tokens
    # with SSO_API_SUBJECT_CLAIM=oid (src/auth/sso_access_tokens.py).
    sso_object_id = db.Column(db.String(255), unique=True, nullable=True)
    # Stable ID of the entry of the LDAP directory this account is linked to
    # (objectGUID of Active Directory as a GUID string, entryUUID elsewhere;
    # LDAP_ID_ATTRIBUTE). NULL for an account that is not linked. While
    # LDAP_ENABLED is true such an account has no local password
    # (src/auth/ldap_signin.py).
    ldap_id = db.Column(db.String(255), unique=True, nullable=True)
    # Time at which the directory check (src/auth/ldap_sync.py) turned the
    # account off, because its entry is gone, disabled in Active Directory or
    # outside LDAP_ALLOWED_GROUPS.
    # NULL for every other account. Only the directory turns such an account
    # on again, at the next check or LDAP sign-in. While LDAP_ENABLED is false
    # the account can sign in (directory_disabled), which removes the mark;
    # until then its API tokens are refused.
    directory_disabled_at = db.Column(db.DateTime, nullable=True)
    is_admin = db.Column(db.Boolean, default=False)
    # The administrator created from ADMIN_USERNAME and ADMIN_EMAIL by
    # scripts/docker_create_admin.py (or backfilled by migration 0031).
    # Immutable afterwards; read by account_approval.is_bootstrap_admin so
    # renaming the account or changing its email does not strip protection.
    bootstrap_admin = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    can_share_publicly = db.Column(db.Boolean, default=True)  # Permission to create public share links
    # Permission to send a meeting bot (src/services/meeting_bots/); off
    # until an administrator turns it on. Migration 0013.
    can_use_meeting_bot = db.Column(db.Boolean, default=False)
    # Permission to identify voices through the API with a token that has the
    # voice scope (src/services/voice_identify.py); off until an administrator
    # turns it on. Migration 0015.
    can_use_voice_identify = db.Column(db.Boolean, default=False)
    # The user's own default bot name and chat notice choice for meeting
    # bots; an empty name means the instance default (meeting_bot_default_name).
    # The notice is on unless the user turned it off. Migration 0013.
    meeting_bot_name = db.Column(db.String(100), nullable=True)
    meeting_bot_notice = db.Column(db.Boolean, default=True)
    recordings = db.relationship('Recording', backref='owner', lazy=True)
    transcription_language = db.Column(db.String(10), nullable=True)  # For ISO 639-1 codes
    output_language = db.Column(db.String(50), nullable=True)  # For full language names like "Spanish"
    # IANA timezone for text the server writes (titles from naming templates) (#412).
    # timezone_mode 'auto': the browser's zone is saved as the user visits;
    # 'fixed': chosen in Account settings. See src/utils/timezones.py.
    timezone = db.Column(db.String(64), nullable=True)
    timezone_mode = db.Column(db.String(8), nullable=True, default='auto')
    ui_language = db.Column(db.String(10), nullable=True, default='en')  # For UI language preference (en, es, fr, zh)
    summary_prompt = db.Column(db.Text, nullable=True)
    title_prompt = db.Column(db.Text, nullable=True)  # Instructions for AI titles (#400)
    extract_events = db.Column(db.Boolean, default=False)  # Enable event extraction from transcripts
    # Inquire content availability (agentic inquire). Transcripts are always
    # available; summaries/notes are optional. NULL = use the admin env
    # default (INQUIRE_DEFAULT_ALLOW_SUMMARIES=true / INQUIRE_DEFAULT_ALLOW_NOTES=false).
    inquire_allow_summaries = db.Column(db.Boolean, nullable=True)
    inquire_allow_notes = db.Column(db.Boolean, nullable=True)
    name = db.Column(db.String(100), nullable=True)
    job_title = db.Column(db.String(100), nullable=True)
    company = db.Column(db.String(100), nullable=True)
    diarize = db.Column(db.Boolean, default=False)

    # Default naming template for title generation
    default_naming_template_id = db.Column(db.Integer, db.ForeignKey('naming_template.id', ondelete='SET NULL'), nullable=True)
    default_naming_template = db.relationship('NamingTemplate', foreign_keys=[default_naming_template_id])

    # Token budget (None = unlimited)
    monthly_token_budget = db.Column(db.Integer, nullable=True)

    # Transcription budget in seconds (None = unlimited)
    monthly_transcription_budget = db.Column(db.Integer, nullable=True)

    # Storage quota in megabytes (None = unlimited, #413)
    storage_quota_mb = db.Column(db.Integer, nullable=True)

    # Email verification fields. The two token columns hold the SHA-256 hash
    # of the token in the emailed link, never the token itself (#693).
    email_verified = db.Column(db.Boolean, default=False)
    # Administrator approval of the account. False means pending: while
    # REGISTRATION_REQUIRES_APPROVAL is on, the account cannot be used
    # (src/services/account_approval.py). The default is False, so that a
    # value forgotten at creation does not give access. In the migration the
    # default is 1: accounts from before the column are approved.
    approved = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    email_verification_token = db.Column(db.String(200), nullable=True, index=True)
    email_verification_sent_at = db.Column(db.DateTime, nullable=True)

    # Password reset fields
    password_reset_token = db.Column(db.String(200), nullable=True, index=True)
    password_reset_sent_at = db.Column(db.DateTime, nullable=True)

    # Email notifications for finished processing (#386). Opt-in: mail nobody
    # asked for is worse than no mail at all, so this defaults off and the
    # sender additionally requires working SMTP and a deliverable address.
    notify_email_on_completion = db.Column(db.Boolean, default=False)

    # Auto speaker labelling settings
    auto_speaker_labelling = db.Column(db.Boolean, default=False)  # Enable auto-labelling when voice confidence exceeds threshold
    auto_speaker_labelling_threshold = db.Column(db.String(10), nullable=True, default='medium')  # 'low', 'medium', 'high'

    # Auto summarization setting (user can disable if admin hasn't globally disabled)
    auto_summarization = db.Column(db.Boolean, default=True)

    # Auto-translation preference (#translation). Off by default.
    auto_translation = db.Column(db.Boolean, default=False)

    # Transcription hints (hotwords and initial prompt for improving ASR accuracy)
    transcription_hotwords = db.Column(db.Text, nullable=True)
    transcription_initial_prompt = db.Column(db.Text, nullable=True)
    # Literal corrections to ASR output. Never sent to the transcription provider.
    transcription_corrections = db.Column(db.Text, nullable=True)

    # Parse meeting date from the uploaded filename (#342). When enabled,
    # a date extracted from the filename takes precedence over file
    # metadata / lastModified when setting meeting_date on upload.
    parse_filename_dates = db.Column(db.Boolean, default=False)
    filename_date_pattern = db.Column(db.String(50), nullable=True, default='auto')  # preset key or 'custom'
    filename_date_regex = db.Column(db.String(500), nullable=True)  # named-group regex for 'custom'

    # Filename template for auto-exported markdown files (#348). Supports
    # {{id}}, {{title}}, {{filename}}, {{date}}, {{datetime}}, {{time}},
    # {{year}}, {{month}}, {{day}}. Null = default "recording_{{id}}"
    # (exact legacy behavior).
    export_filename_template = db.Column(db.String(500), nullable=True)

    # Include timestamps in the transcript sent to the summarizer / chat (#304).
    # Independent per feature; the *_template_id selects a transcript template to
    # format the timestamps (null = a built-in default timestamp format).
    summary_include_timestamps = db.Column(db.Boolean, default=False)
    summary_timestamp_template_id = db.Column(db.Integer, db.ForeignKey('transcript_template.id', ondelete='SET NULL'), nullable=True)
    chat_include_timestamps = db.Column(db.Boolean, default=False)
    # Give the summarizer the owner's notes on the recording (#440). Off by
    # default, so existing summaries are generated as before.
    summary_include_notes = db.Column(db.Boolean, default=False)
    chat_timestamp_template_id = db.Column(db.Integer, db.ForeignKey('transcript_template.id', ondelete='SET NULL'), nullable=True)

    # UI/display preferences
    show_timestamps_simple_view = db.Column(db.Boolean, default=False)
    editor_autosave = db.Column(db.Boolean, default=False)
    # Keyboard shortcuts in the web app (docs/user-guide/keyboard-shortcuts.md).
    # On unless the user turns them off; NULL (an account from before the
    # column) means on.
    keyboard_shortcuts = db.Column(db.Boolean, default=True)
    # Keep the replaced texts of the user's own recordings while the administrator
    # allows it (src/services/version_history.py). NULL means on.
    keep_version_history = db.Column(db.Boolean, default=True)
    # Keep saved Ambrose chats for this account. NULL means on.
    keep_chat_history = db.Column(db.Boolean, default=True)
    # The recording page. Speaker stats (the fold docked in the Summary tab
    # and the sheet on a phone) are shown unless the user turns them off; NULL
    # means shown. The files of a recording are docked at the bottom ('below')
    # or the top ('above') of the Notes tab, the speaker stats likewise in the
    # Summary tab; NULL means below.
    show_speaker_stats = db.Column(db.Boolean, default=True)
    files_position = db.Column(db.String(10), nullable=True)
    stats_position = db.Column(db.String(10), nullable=True)
    # Speaker-count entry mode in transcription UIs: 'range' (min/max)
    # or 'single' (one count, stored as min == max). Null means 'range' (#362).
    speaker_count_mode = db.Column(db.String(10), nullable=True)
    # Light/dark mode and color scheme chosen in the app (D#419). Null until
    # the user changes them; until then each browser keeps its own setting.
    theme_dark_mode = db.Column(db.Boolean, nullable=True)
    theme_color_scheme = db.Column(db.String(16), nullable=True)
    # UI theme (src/config/ui_themes.py), saved when the user picks one.
    # Null means the default theme; an id that is unknown or no longer
    # available is shown as the default as well.
    ui_theme = db.Column(db.String(32), nullable=True)
    # The assistant's name in the interface (src/utils/assistant_name.py).
    # Null means the default, Ambrose.
    assistant_name = db.Column(db.String(40), nullable=True)
    # Release whose "What's new" notes the user has seen (src.config.version
    # release_key). NULL for accounts from before the column, so they see the
    # current notes once; new accounts start at the current release.
    whats_new_seen = db.Column(db.String(32), nullable=True, default=lambda: _current_release_key())
    # Audio player placement in the recording-detail view. 'bottom'
    # (default) keeps the player anchored under the content columns;
    # 'top' renders it above the columns so it sits closer to the
    # title bar. User-configurable from the Display tab in settings.
    audio_player_position = db.Column(db.String(10), default='bottom')
    # The settings with an admin default (src/services/user_defaults.py) that
    # were changed on this account after it was created: ',key,key,'. A change
    # of a default is never applied to an account for a setting listed here.
    # Written by the before_update listener in user_defaults.
    chosen_settings = db.Column(db.Text, nullable=True)
    # Sort the recordings list opens with in a browser that has not saved its own
    # choice yet: 'created_at' (date added) or 'meeting_date'. NULL means 'created_at'.
    default_recording_sort = db.Column(db.String(16), nullable=True)
    # Raised when the password is set (#437), which signs the account out of
    # every browser: the login id that Flask-Login keeps in the session and
    # the remember-me cookie carries it, and an id with an older value is
    # refused. Null and 0 keep the plain id, so sign-ins made before the
    # column existed stay valid until the password is next set. A new account
    # starts at a random version (_first_session_version).
    session_version = db.Column(db.Integer, nullable=True, default=lambda: _first_session_version())
    # Whether a sign-out ends the sessions of every browser of the account.
    # NULL: never chosen, the default of the administrator applies. Read
    # through session_policy.signs_out_everywhere, which also knows the
    # administrator's "always".
    sign_out_everywhere = db.Column(db.Boolean, nullable=True)

    # Time of the last use of the account (browser session or API token), for
    # the "Last active" column of the admin user list. NULL means never. Only
    # this one time is kept, no history. Written at most once per five minutes,
    # outside the session of the request; see src/services/last_active.py.
    last_seen_at = db.Column(db.DateTime, nullable=True)

    def get_id(self):
        version = self.session_version or 0
        return f"{self.id}:{version}" if version else str(self.id)

    @property
    def directory_disabled(self):
        """Whether the directory check turned the account off and LDAP sign-in is on."""
        if not self.directory_disabled_at:
            return False
        from src.auth.ldap_signin import is_ldap_flag_on
        return is_ldap_flag_on()

    @property
    def is_active(self):
        """Flask-Login: an account turned off by the directory cannot sign in."""
        return not self.directory_disabled

    def end_all_sessions(self):
        """Sign the account out of every browser (see session_version)."""
        self.session_version = (self.session_version or 0) + 1

    def __repr__(self):
        return f"User('{self.username}', '{self.email}')"

    @staticmethod
    def normalize_email(value):
        """Canonical email form for storage and lookup: trimmed + lowercased.

        Email addresses are case-insensitive in practice (the domain always,
        the local part at every real provider), so normalizing on write keeps
        stored data clean and normalizing input before a lookup keeps matching
        consistent. Also strips the stray whitespace mobile autofill appends.
        """
        return value.strip().lower() if value else value

    @classmethod
    def find_by_email(cls, email):
        """Case-insensitive lookup by email.

        The column is compared in any case of its letters, so a user whose
        address was stored mixed-case (before normalization existed, or via
        an SSO provider) still resolves, with no migration required. Letters
        outside ASCII are folded on SQLite too (text_equals, #837).
        """
        if not email:
            return None
        from src.utils.search import text_equals
        return cls.query.filter(
            text_equals(cls.email, cls.normalize_email(email))
        ).first()


class Speaker(db.Model):
    """Speaker model for tracking voice profiles used in diarization."""

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_used = db.Column(db.DateTime, default=datetime.utcnow)
    use_count = db.Column(db.Integer, default=1)

    # Voice embedding fields (256 dimensions from WhisperX)
    average_embedding = db.Column(db.LargeBinary, nullable=True)  # Binary numpy array (256 × 4 bytes = 1024 bytes)
    embeddings_history = db.Column(db.JSON, nullable=True)  # List of metadata: [{recording_id, timestamp, similarity}, ...]
    embedding_count = db.Column(db.Integer, default=0)  # Number of embeddings collected
    confidence_score = db.Column(db.Float, nullable=True)  # 0-1 score based on embedding consistency
    # Contact details the owner gives a speaker (mailr spec G6). Personal data
    # of a third party: shown to the speaker's owner only.
    email = db.Column(db.String(320), nullable=True)
    aliases = db.Column(db.Text, nullable=True)  # JSON list of other names
    updated_at = db.Column(db.DateTime, nullable=True, onupdate=datetime.utcnow)

    # Relationship to user
    user = db.relationship('User', backref=db.backref('speakers', lazy=True, cascade='all, delete-orphan'))

    def to_dict(self):
        """Convert model to dictionary representation."""
        return {
            'id': self.id,
            'name': self.name,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'last_used': self.last_used.isoformat() if self.last_used else None,
            'use_count': self.use_count,
            'embedding_count': self.embedding_count,
            'confidence_score': self.confidence_score
        }
