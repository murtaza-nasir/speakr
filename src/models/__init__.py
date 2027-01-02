"""
Database models package for the Speakr application.

This package contains all database models organized by domain:
- User and authentication models
- Recording and transcript models
- Sharing models (public and internal)
- Organization models (groups and tags)
- Event, template, and search session models
- System configuration models
"""

# Import database instance
from src.database import db

# Import all models
from .user import User, Speaker
from .voice import VoiceEmbeddingSpace, SpeakerVoiceSample
from .api_token import APIToken, APITokenTag
from .login_failure import LoginFailure
from .pending_login_failure import PendingLoginFailure
from .sso_browser_session import SSOBrowserSession
from .ldap_account_revocation import LDAPAccountRevocation
from .speaker_snippet import SpeakerSnippet
from .recording import Recording, RecordingTombstone, TranscriptChunk
from .attachment import RecordingAttachment
from .external_ref import RecordingExternalRef
from .sharing import Share, InternalShare, SharedRecordingState
from .organization import Group, GroupMembership, Tag, RecordingTag, Folder
from .permission import PermissionGrant
from .events import Event
from .templates import TranscriptTemplate
from .naming_template import NamingTemplate
from .export_template import ExportTemplate
from .initial_prompt_template import InitialPromptTemplate
from .inquire import InquireSession
from .ambrose_chat import AmbroseChat, AmbroseChatMessage, AmbroseChatRecording
from .system import SystemSetting
from .audit import AuditEvent, ShareAuditLog
from .push_subscription import PushSubscription
from .notification import (
    Notification,
    NOTIFICATION_LEVELS,
    KIND_VOICE_EMBEDDING_CHANGED,
)
from .processing_job import ProcessingJob
from .meeting_bot import MeetingBot, MeetingBotRequest
from .meeting_calendar import CalendarConnection, CalendarMeeting, CalendarSeries
from .live_text import LiveText, LiveTextSegment
from .text_version import TextVersion
from .recording_session import RecordingSession, RECORDING_SESSION_KINDS, RECORDING_SESSION_STATUSES
from .upload_join import UploadJoinPart
from .client_upload import ClientUpload
from .token_usage import TokenUsage
from .transcription_usage import TranscriptionUsage
from .webhook import (
    Webhook,
    WebhookDelivery,
    WEBHOOK_EVENT_TYPES,
    WEBHOOK_DELIVERY_STATUSES,
    generate_webhook_secret,
)

# Export all models
__all__ = [
    # Database instance
    'db',
    # User models
    'User',
    'Speaker',
    'VoiceEmbeddingSpace',
    'SpeakerVoiceSample',
    'APIToken',
    'APITokenTag',
    'LoginFailure',
    'PendingLoginFailure',
    'SSOBrowserSession',
    'LDAPAccountRevocation',
    'SpeakerSnippet',
    # Recording models
    'Recording',
    'RecordingAttachment',
    'TranscriptChunk', 'RecordingTombstone', 'RecordingExternalRef',
    # Sharing models
    'Share',
    'InternalShare',
    'SharedRecordingState',
    'ShareAuditLog',
    'AuditEvent',
    # Organization models
    'Group',
    'GroupMembership',
    'Tag',
    'RecordingTag',
    'Folder',
    'PermissionGrant',
    # Other models
    'Event',
    'TranscriptTemplate',
    'NamingTemplate',
    'ExportTemplate',
    'InitialPromptTemplate',
    'InquireSession',
    'AmbroseChat',
    'AmbroseChatMessage',
    'AmbroseChatRecording',
    'SystemSetting',
    'PushSubscription',
    'Notification',
    'NOTIFICATION_LEVELS',
    'KIND_VOICE_EMBEDDING_CHANGED',
    'ProcessingJob',
    'MeetingBot',
    'MeetingBotRequest',
    'CalendarConnection',
    'CalendarMeeting',
    'CalendarSeries',
    'RecordingSession',
    'LiveText',
    'LiveTextSegment',
    'TextVersion',
    'UploadJoinPart',
    'ClientUpload',
    'RECORDING_SESSION_KINDS',
    'RECORDING_SESSION_STATUSES',
    'TokenUsage',
    'TranscriptionUsage',
    'Webhook',
    'WebhookDelivery',
    'WEBHOOK_EVENT_TYPES',
    'WEBHOOK_DELIVERY_STATUSES',
    'generate_webhook_secret',
]

# Registers the listener that lists the settings changed on an account (#584).
from src.services import user_defaults as _user_defaults  # noqa: E402,F401
