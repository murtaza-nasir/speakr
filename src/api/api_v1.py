"""
API v1 - RESTful API for external integrations.

This blueprint provides a comprehensive REST API for:
- Dashboard widgets (gethomepage.dev, etc.)
- Automation tools (n8n, Zapier, etc.)
- Third-party integrations

All endpoints require token authentication via:
- Authorization: Bearer <token>
- X-API-Token: <token>
- API-Token: <token>
- ?token=<token> query parameter (deprecated; off unless api_query_tokens_enabled
  is on, and then GET and HEAD only, #500, #688)
"""

import os
import re
import json
import math
from datetime import datetime, date, timedelta, timezone
from functools import wraps

from src.services import recording_access
from src.services.recording_access import has_recording_access, is_owner, owned_condition
from src.services.recording_list import deferred_long_columns
from src.utils.dates import FILTER_DATE_MAX, FILTER_DATE_MIN, MeetingDateError, parse_meeting_date
from src.utils.request_body import (flag_fields, id_args_error, json_body, json_object_body, is_db_id, is_int_list,
                                    parse_flag, str_field)

from flask import Blueprint, jsonify, request, current_app, redirect
from flask_login import login_required, current_user
from src.utils.token_auth import public_route, require_scope, token_rate_key
from src.services import audit
from src.utils.speaker_labels import (MAX_SPEAKER_NAME_LENGTH, clean_participants, is_generic_speaker_label,
                                      real_speaker_names, speaker_map_name_too_long, speaker_name_too_long)
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.utils import secure_filename

from src.config import settings_spec
from src.database import db
from src.services.recording_state import get_user_archived, set_user_archived
from src.models import Recording, User, Tag, RecordingTag, Speaker, Event, TranscriptTemplate
from src.models.processing_job import ProcessingJob
from src.models.recording_status import RECORDING_STATUSES, RUNNING_STATUSES, SETTLED_STATUSES, WAITING_STATUSES
from src.services.budget import site_usage, usage_summary
from src.file_exporter import format_transcription_with_template
from src.api.recordings import (
    ingest_uploaded_recording,
)
from src.services.storage import get_storage_service
from src.utils.mime import (served_media_mime, recording_media_response,
                            stale_media_redirect_response)
from src.utils.token_auth import load_user_from_token_value
from src.utils.localization import api_error, translate
from src.utils.error_text import log_failure
from src.utils.metadata_limits import PARTICIPANTS_MAX_CHARS, metadata_error
from src.utils.assistant_limits import MAX_QUESTION_CHARS, checked_history, checked_question
from src.utils.route_errors import unexpected_error_body
from src.services.recording_deletion import MAX_BATCH_DELETE
from src.services.reprocessing import MAX_BATCH_REPROCESS

# Create blueprint with /api/v1 prefix
api_v1_bp = Blueprint('api_v1', __name__, url_prefix='/api/v1')

# Global helpers (will be injected from app)
get_user_recording_status = None
set_user_recording_status = None
enrich_recording_dict_with_user_status = None
bcrypt = None
csrf = None
limiter = None
chunking_service = None


def init_api_v1_helpers(**kwargs):
    """Initialize helper functions and extensions from app."""
    global get_user_recording_status, set_user_recording_status
    global enrich_recording_dict_with_user_status, bcrypt, csrf, limiter, chunking_service
    get_user_recording_status = kwargs.get('get_user_recording_status')
    set_user_recording_status = kwargs.get('set_user_recording_status')
    enrich_recording_dict_with_user_status = kwargs.get('enrich_recording_dict_with_user_status')
    bcrypt = kwargs.get('bcrypt')
    csrf = kwargs.get('csrf')
    limiter = kwargs.get('limiter')
    chunking_service = kwargs.get('chunking_service')


from src.utils.rate_limit import make_rate_limit as _make_rate_limit

rate_limit = _make_rate_limit(lambda: limiter)


def format_bytes(bytes_value: int) -> str:
    """Format bytes to human-readable string."""
    if bytes_value is None:
        bytes_value = 0
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if bytes_value < 1024:
            return f"{bytes_value:.1f} {unit}"
        bytes_value /= 1024
    return f"{bytes_value:.1f} PB"


# =============================================================================
# OpenAPI Documentation
# =============================================================================

OPENAPI_SPEC = {
    "openapi": "3.0.3",
    "info": {
        "title": "Speakr API",
        "description": "REST API for Speakr - Audio transcription and note-taking application.\n\n## Authentication\nMost endpoints require token authentication via one of:\n- `Authorization: Bearer <token>`\n- `X-API-Token: <token>`\n- `API-Token: <token>`\n- `?token=<token>` query parameter (deprecated, off by default)\n\nA header is the preferred way to send a token. A token in `?token=` is accepted only when the administrator turns on `api_query_tokens_enabled`; otherwise a request that carries the token only in the query string gets `401` with the code `query_token_disabled`, on every method. When it is on, a token in `?token=` is accepted only on GET requests; any other method that carries the token only in the query string gets `401` with the code `query_token_read_only`. Every response to a request that uses `?token=` carries the header `Deprecation: true`.\n\nThe ASR Voice Recorder integration is the one exception: its required multipart `secret` field contains the personal Speakr API token because that client cannot set custom authorization headers. Generate tokens in Settings > API Tokens.",
        "version": "1.0.0"
    },
    "servers": [{"url": "/api/v1", "description": "API v1"}],
    "components": {
        "securitySchemes": {
            "bearerAuth": {"type": "http", "scheme": "bearer",
                           "description": "A personal API token or, when the administrator turns on SSO access "
                                          "tokens, the JWT access token that an allowed app received from the same "
                                          "OIDC provider as Speakr. Tokens may carry scopes: read, write, upload, "
                                          "process, share, delete, webhooks, account, voice. A token with no scopes "
                                          "(reported as [\"full\"]) has every scope except voice, which a token "
                                          "has only when its scope list names it. An SSO access token has the "
                                          "scopes the administrator sets in SSO_API_SCOPES (default read), never "
                                          "voice. Each "
                                          "operation lists the scopes it needs in x-required-scopes; a scoped token "
                                          "without them gets 403 insufficient_scope. Scoped tokens work only in a "
                                          "header."},
            "apiKeyHeader": {"type": "apiKey", "in": "header", "name": "X-API-Token"},
            "apiKeyQuery": {"type": "apiKey", "in": "query", "name": "token", "x-deprecated": True,
                            "description": "Deprecated, and off by default: unless the administrator turns on "
                                           "api_query_tokens_enabled, a token here gets 401 query_token_disabled. "
                                           "When it is on, a token here is accepted only on GET (and HEAD) requests; "
                                           "any other method that carries the token only here gets 401 query_token_read_only. "
                                           "Responses carry the header Deprecation: true. Send the token in "
                                           "the Authorization header instead. Scoped tokens are not accepted here."}
        },
        "schemas": {
            "Recording": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "title": {"type": "string"},
                    "status": {"type": "string", "enum": list(RECORDING_STATUSES)},
                    "created_at": {"type": "string", "format": "date-time"},
                    "meeting_date": {"type": "string", "format": "date-time"},
                    "file_size": {"type": "integer"},
                    "audio_duration": {"type": "number", "description": "Audio duration in seconds"},
                    "transcription_duration_seconds": {"type": "integer", "description": "Wall-clock seconds spent transcribing"},
                    "summarization_duration_seconds": {"type": "integer", "description": "Wall-clock seconds spent summarizing"},
                    "translation_duration_seconds": {"type": "integer", "description": "Wall-clock seconds spent translating the transcription"},
                    "has_transcription": {"type": "boolean", "description": "List entries only"},
                    "has_summary": {"type": "boolean", "description": "List entries only"},
                    "has_translation": {"type": "boolean", "description": "List entries only: a translation of the transcription is stored"},
                    "transcription_translation_language": {"type": "string", "nullable": True, "description": "Detail endpoint only: language of the stored translation, null when there is none"},
                    "transcription_translation": {"type": "string", "nullable": True, "description": "Detail endpoint only, and only when translation is named in include: the stored translation, formatted like transcription"},
                    "participants": {"type": "string"},
                    "is_inbox": {"type": "boolean"},
                    "is_highlighted": {"type": "boolean"},
                    "is_archived": {"type": "boolean", "description": "Hidden from the main list in the web app; nothing is deleted"},
                    "deletion_exempt": {"type": "boolean", "description": "If true, recording is exempt from auto-deletion"},
                    "prompt_variables": {"type": "object", "description": "Per-recording {{name}} substitutions used when summarising"},
                    "folder_id": {"type": "integer", "nullable": True},
                    "folder": {"type": "object", "nullable": True, "properties": {"id": {"type": "integer"}, "name": {"type": "string"}}},
                    "events": {"type": "array", "description": "Calendar events extracted from the recording (detail endpoint only)", "items": {"type": "object"}},
                    "tags": {"type": "array", "items": {"$ref": "#/components/schemas/Tag"}},
                    "keep_audio_only": {"type": "boolean", "description": "True if the upload was processed in audio-only mode (video stream discarded). Set at upload time; immutable via PATCH."},
                    "updated_at": {"type": "string", "format": "date-time", "description": "Last change a client can see; starts at created_at"},
                    "is_shared": {"type": "boolean"},
                    "owner": {"type": "object", "nullable": True},
                    "share": {"type": "object", "nullable": True},
                    "external_refs": {"type": "array", "items": {"type": "object"}}
                }
            },
            "Tag": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "name": {"type": "string"},
                    "group_id": {"type": "integer", "nullable": True, "description": "Group of a group tag; null for a personal tag"},
                    "is_group_tag": {"type": "boolean"},
                    "color": {"type": "string"},
                    "custom_prompt": {"type": "string"},
                    "title_prompt": {"type": "string"},
                    "default_language": {"type": "string"},
                    "default_min_speakers": {"type": "integer"},
                    "default_max_speakers": {"type": "integer"},
                    "default_hotwords": {"type": "string"},
                    "default_initial_prompt": {"type": "string"},
                    "default_transcription_model": {"type": "string"},
                    "retention_days": {"type": "integer", "nullable": True},
                    "protect_from_deletion": {"type": "boolean"},
                    "is_auto_process": {"type": "boolean"}
                }
            },
            "Folder": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "name": {"type": "string"},
                    "color": {"type": "string"},
                    "group_id": {"type": "integer", "nullable": True},
                    "parent_id": {"type": "integer", "nullable": True, "description": "Parent folder id; null for a top-level folder"},
                    "is_group_folder": {"type": "boolean"},
                    "auto_share_on_apply": {"type": "boolean", "description": "Group folders: recordings in the folder are shared with every group member"},
                    "share_with_group_lead": {"type": "boolean", "description": "Group folders: recordings in the folder are shared with the group admins"},
                    "custom_prompt": {"type": "string"},
                    "title_prompt": {"type": "string"},
                    "default_language": {"type": "string"},
                    "default_min_speakers": {"type": "integer"},
                    "default_max_speakers": {"type": "integer"},
                    "default_hotwords": {"type": "string"},
                    "default_initial_prompt": {"type": "string"},
                    "default_transcription_model": {"type": "string"},
                    "protect_from_deletion": {"type": "boolean"},
                    "retention_days": {"type": "integer", "nullable": True},
                    "recording_count": {"type": "integer", "description": "Recordings assigned directly to this folder"},
                    "total_recording_count": {"type": "integer", "description": "Direct recordings plus recordings in all descendant folders"}
                }
            },
            "Speaker": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "name": {"type": "string"},
                    "use_count": {"type": "integer"},
                    "has_voice_profile": {"type": "boolean"}
                }
            },
            "Error": {
                "type": "object",
                "properties": {"error": {"type": "string"},
                               "code": {"type": "string", "description": "Machine-readable error code, e.g. insufficient_scope"}}
            },
            "TokenInfo": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "name": {"type": "string"},
                    "scopes": {"type": "array", "items": {"type": "string"}},
                    "created_at": {"type": "string", "format": "date-time"},
                    "expires_at": {"type": "string", "format": "date-time", "nullable": True},
                    "last_used_at": {"type": "string", "format": "date-time", "nullable": True},
                    "via": {"type": "string", "enum": ["header", "query"]},
                    "sso_client_id": {"type": "string", "nullable": True,
                                      "description": "For an SSO access token: the OIDC client it was issued to; "
                                                     "id is null then. For an API token created through the "
                                                     "SSO token exchange: the client that exchanged. Null for "
                                                     "any other token."},
                    "sso_client_name": {"type": "string", "nullable": True,
                                        "description": "The display name of that client from "
                                                       "sso_api_client_names, or null when it has none."}
                }
            },
            "Capabilities": {
                "type": "object",
                "properties": {
                    "speakr_version": {"type": "string"},
                    "api_version": {"type": "string"},
                    "features": {"type": "object", "additionalProperties": True,
                                 "description": "Feature flags; a missing key means false"},
                    "models_local": {"type": "boolean"}
                }
            },
            "ExternalRef": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "system": {"type": "string"},
                    "kind": {"type": "string"},
                    "ref": {"type": "string"},
                    "url": {"type": "string", "nullable": True},
                    "label": {"type": "string", "nullable": True},
                    "created_at": {"type": "string", "format": "date-time"}
                }
            },
            "ExternalRefInput": {
                "type": "object",
                "required": ["system", "kind", "ref"],
                "properties": {
                    "system": {"type": "string", "pattern": "^[a-z0-9_.-]{1,40}$"},
                    "kind": {"type": "string", "pattern": "^[a-z0-9_.-]{1,40}$"},
                    "ref": {"type": "string", "minLength": 1, "maxLength": 500},
                    "url": {"type": "string", "maxLength": 1000, "pattern": "^[hH][tT][tT][pP][sS]?://\\S+$", "nullable": True},
                    "label": {"type": "string", "maxLength": 200, "nullable": True}
                }
            },
            "Share": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "share_summary": {"type": "boolean"},
                    "share_notes": {"type": "boolean"},
                    "share_attachments": {"type": "boolean"},
                    "created_at": {"type": "string", "format": "date-time"},
                    "expires_at": {"type": "string", "format": "date-time", "nullable": True},
                    "active": {"type": "boolean"},
                    "share_url": {"type": "string", "description": "Present in list responses"}
                }
            },
            "Webhook": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "user_id": {"type": "integer"},
                    "name": {"type": "string"},
                    "url": {"type": "string"},
                    "allow_http": {"type": "boolean"},
                    "include_shared": {"type": "boolean"},
                    "events": {"type": "array", "items": {"type": "string"}},
                    "enabled": {"type": "boolean"},
                    "auto_paused": {"type": "boolean"},
                    "consecutive_failures": {"type": "integer"},
                    "created_at": {"type": "string", "format": "date-time"},
                    "updated_at": {"type": "string", "format": "date-time"},
                    "last_delivery_at": {"type": "string", "format": "date-time", "nullable": True},
                    "previous_secret_valid_until": {"type": "string", "format": "date-time", "nullable": True},
                    "secret": {"type": "string",
                               "description": "Returned only on creation and secret rotation"}
                }
            },
            "WebhookDelivery": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "webhook_id": {"type": "integer"},
                    "event_id": {"type": "string"},
                    "event_type": {"type": "string"},
                    "attempt_count": {"type": "integer"},
                    "status": {"type": "string"},
                    "response_status": {"type": "integer", "nullable": True},
                    "response_body_preview": {"type": "string", "nullable": True},
                    "error_message": {"type": "string", "nullable": True},
                    "next_retry_at": {"type": "string", "format": "date-time", "nullable": True},
                    "created_at": {"type": "string", "format": "date-time"},
                    "delivered_at": {"type": "string", "format": "date-time", "nullable": True},
                    "payload": {"type": "string", "description": "Present on the single-delivery endpoint"}
                }
            }
        }
    },
    "security": [{"bearerAuth": []}, {"apiKeyHeader": []}, {"apiKeyQuery": []}],
    "paths": {
        "/tokens/current": {
            "get": {
                "tags": ["Tokens"],
                "summary": "The API token used for this request",
                "description": "Any valid token, no scope needed. A session request gets 404.",
                "responses": {"200": {"description": "Token details",
                                      "content": {"application/json": {"schema": {"$ref": "#/components/schemas/TokenInfo"}}}},
                              "404": {"description": "No API token in this request"}}
            },
            "delete": {
                "tags": ["Tokens"],
                "summary": "Revoke the API token used for this request",
                "description": "Any valid API token, full or scoped, no scope needed. Only the token that "
                               "authenticates the request is revoked; afterwards it gets 401. A request made "
                               "with an SSO access token or a browser session gets 400 no_api_token.",
                "responses": {"200": {"description": "Token revoked"},
                              "400": {"description": "No API token in this request (no_api_token)"}}
            }
        },
        "/capabilities": {
            "get": {
                "tags": ["Tokens"],
                "summary": "Features this instance supports",
                "description": "Any valid token or session. Clients read features here, never from the version string.",
                "responses": {"200": {"description": "Capabilities",
                                      "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Capabilities"}}}}}
            }
        },
        "/sso/status": {
            "get": {
                "tags": ["Tokens"],
                "summary": "Whether SSO token exchange is available",
                "description": "No authentication. An app that signs users in through the same OIDC provider "
                               "reads here whether it can exchange a user's access token. "
                               "exchange_client_allowed is null unless client_id is given; it is true only "
                               "when that client ID is in both sso_api_allowed_clients and "
                               "sso_api_exchange_clients. Rate-limited per IP address.",
                "security": [],
                "parameters": [
                    {"name": "client_id", "in": "query", "required": False, "schema": {"type": "string"}}
                ],
                "responses": {"200": {"description": "SSO status",
                                      "content": {"application/json": {"schema": {
                                          "type": "object",
                                          "properties": {
                                              "sso_token_exchange": {"type": "boolean"},
                                              "exchange_client_allowed": {"type": "boolean", "nullable": True},
                                          }}}}},
                              "429": {"description": "Too many requests from this address"}}
            }
        },
        "/search": {
            "get": {
                "tags": ["Recordings"],
                "summary": "Search titles, participants, notes, summaries and transcripts",
                "description": "Keyword search over every recording you own, or semantic search through the Inquire index (mode=semantic). Transcript hits carry segment_index, start_time, end_time and speaker.",
                "parameters": [
                    {"name": "q", "in": "query", "required": True, "schema": {"type": "string"}},
                    {"name": "mode", "in": "query", "required": False, "schema": {"type": "string"}},
                    {"name": "fields", "in": "query", "required": False, "schema": {"type": "string"}},
                    {"name": "scope", "in": "query", "required": False, "schema": {"type": "string"}},
                    {"name": "recording_ids", "in": "query", "required": False, "schema": {"type": "string"}},
                    {"name": "tag_id", "in": "query", "required": False, "schema": {"type": "integer"}},
                    {"name": "folder_id", "in": "query", "required": False, "schema": {"type": "string"}},
                    {"name": "include_children", "in": "query", "required": False, "schema": {"type": "boolean"}, "description": "With folder_id, also search the recordings in all descendant folders"},
                    {"name": "speaker", "in": "query", "required": False, "schema": {"type": "string"}},
                    {"name": "date_from", "in": "query", "required": False, "schema": {"type": "string"}},
                    {"name": "date_to", "in": "query", "required": False, "schema": {"type": "string"}},
                    {"name": "date_field", "in": "query", "required": False, "schema": {"type": "string"}},
                    {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer"}},
                    {"name": "page", "in": "query", "required": False, "schema": {"type": "integer"}}
                ],
                "responses": {"200": {"description": "Hits"}, "400": {"description": "invalid_parameter"},
                              "409": {"description": "semantic_unavailable"}}
            }
        },
        "/recordings/changes": {
            "get": {
                "tags": ["Recordings"],
                "summary": "Changes to your recordings since a cursor",
                "description": "Each create, edit and delete once, in latest state. Store next_cursor after every answer. 410 cursor_expired: start again without a cursor.",
                "parameters": [
                    {"name": "cursor", "in": "query", "schema": {"type": "string"}},
                    {"name": "limit", "in": "query", "schema": {"type": "integer", "default": 100, "minimum": 1, "maximum": 500}},
                    {"name": "scope", "in": "query", "schema": {"type": "string", "enum": ["own", "shared", "all"], "default": "own"}}
                ],
                "responses": {
                    "200": {"description": "A page of changes", "content": {"application/json": {"schema": {
                        "type": "object",
                        "properties": {
                            "changes": {"type": "array", "items": {"type": "object", "properties": {
                                "type": {"type": "string", "enum": ["upsert", "delete"]},
                                "recording": {"$ref": "#/components/schemas/Recording"},
                                "id": {"type": "integer"},
                                "deleted_at": {"type": "string", "format": "date-time"},
                                "reason": {"type": "string", "enum": ["deleted", "retention", "access_revoked"]}}}},
                            "next_cursor": {"type": "string"},
                            "has_more": {"type": "boolean"}}}}}},
                    "400": {"description": "invalid_parameter"},
                    "410": {"description": "cursor_expired"}
                }
            }
        },
        "/stats": {
            "get": {
                "tags": ["Stats"],
                "summary": "Get system statistics",
                "description": "Returns stats compatible with gethomepage.dev widgets. recordings.pending counts PENDING and QUEUED recordings; recordings.processing counts STITCHING, PROCESSING and SUMMARIZING.",
                "parameters": [{"name": "scope", "in": "query", "schema": {"type": "string", "enum": ["user", "all"], "default": "user"}, "description": "user=personal stats, all=global (admin only)"}],
                "responses": {"200": {"description": "Stats object"}}
            }
        },
        "/users/me": {
            "get": {
                "tags": ["Users"],
                "summary": "Get current user profile",
                "description": "Returns the authenticated user's profile (id, username, email, name, role flags, can_share_publicly, can_create_groups, preferences), group memberships, and storage (used_bytes, quota_bytes, available_bytes; quota_bytes is null when there is no quota).",
                "responses": {"200": {"description": "User profile object"}}
            }
        },
        "/recordings": {
            "get": {
                "tags": ["Recordings"],
                "summary": "List recordings",
                "parameters": [
                    {"name": "page", "in": "query", "schema": {"type": "integer", "default": 1}},
                    {"name": "per_page", "in": "query", "schema": {"type": "integer", "default": 25, "maximum": 100}},
                    {"name": "status", "in": "query", "schema": {"type": "string", "enum": ["all", "pending", "processing", "completed", "failed"]}, "description": "pending: PENDING or QUEUED; processing: STITCHING, PROCESSING or SUMMARIZING"},
                    {"name": "sort_by", "in": "query", "schema": {"type": "string", "enum": ["created_at", "meeting_date", "title", "file_size", "status", "updated_at"]}},
                    {"name": "updated_since", "in": "query", "schema": {"type": "string", "format": "date-time"}, "description": "Only recordings changed after this time"},
                    {"name": "date_from", "in": "query", "schema": {"type": "string"}, "description": "ISO 8601 date or date-time from 1800 to 2100; a bad value is a 400"},
                    {"name": "date_to", "in": "query", "schema": {"type": "string"}, "description": "ISO 8601 date (that whole day) or date-time from 1800 to 2100; a bad value is a 400"},
                    {"name": "date_field", "in": "query", "schema": {"type": "string", "enum": ["created_at", "meeting_date"], "default": "created_at"}, "description": "What date_from and date_to filter"},
                    {"name": "scope", "in": "query", "schema": {"type": "string", "enum": ["own", "shared", "all"], "default": "own"}},
                    {"name": "owner_id", "in": "query", "schema": {"type": "integer"}},
                    {"name": "sort_order", "in": "query", "schema": {"type": "string", "enum": ["asc", "desc"]}},
                    {"name": "tag_id", "in": "query", "schema": {"type": "integer"}},
                    {"name": "archived", "in": "query", "schema": {"type": "boolean"}, "description": "true: only archived recordings; false: only unarchived. Omitted: both, as before."},
                    {"name": "folder_id", "in": "query", "schema": {"type": "string"}, "description": "Filter by folder. Pass an integer folder id to list recordings in that folder, or the literal 'none' to list recordings not in any folder. Omit for no filter."},
                    {"name": "include_children", "in": "query", "schema": {"type": "boolean"}, "description": "With folder_id, also include recordings in all descendant folders"},
                    {"name": "q", "in": "query", "schema": {"type": "string"}, "description": "Search query"}
                ],
                "responses": {"200": {"description": "Paginated list of recordings"},
                              "400": {"description": "Invalid parameter (invalid_parameter), such as a bad date_from, date_to, updated_since or folder_id"}}
            }
        },
        "/recordings/{id}": {
            "get": {
                "tags": ["Recordings"],
                "summary": "Get recording details",
                "parameters": [
                    {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}},
                    {"name": "format", "in": "query", "schema": {"type": "string", "enum": ["full", "minimal"]}, "description": "minimal excludes large text fields"},
                    {"name": "include", "in": "query", "schema": {"type": "string"}, "description": "Comma-separated: transcription,summary,notes,translation. Default: transcription,summary,notes. The translation text (transcription_translation) is returned only when translation is named here."}
                ],
                "responses": {"200": {"description": "Recording details"}, "404": {"description": "Not found"}}
            },
            "patch": {
                "tags": ["Recordings"],
                "summary": "Update recording",
                "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {"title": {"type": "string"}, "participants": {"type": "string"}, "notes": {"type": "string"}, "summary": {"type": "string"}, "meeting_date": {"type": "string"}, "is_inbox": {"type": "boolean"}, "is_highlighted": {"type": "boolean"}, "is_archived": {"type": "boolean"}, "folder_id": {"type": "integer", "nullable": True, "description": "Move recording to this folder, or null to remove from any folder. Caller must have access to the target folder."}}}}}},
                "responses": {"200": {"description": "Updated recording"}, "403": {"description": "No access to target folder"}, "404": {"description": "Recording or folder not found"}}
            },
            "delete": {
                "tags": ["Recordings"],
                "summary": "Delete recording",
                "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "responses": {"200": {"description": "Deleted"}, "403": {"description": "Permission denied"}}
            }
        },
        "/recordings/{id}/transcript": {
            "get": {
                "tags": ["Recordings"],
                "summary": "Get transcript",
                "parameters": [
                    {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}},
                    {"name": "format", "in": "query", "schema": {"type": "string", "enum": ["json", "text", "srt", "vtt"], "default": "json"}},
                    {"name": "translation", "in": "query", "schema": {"type": "boolean"}, "description": "true, 1 or yes: the stored translation is the source, in every format. 404 with the code no_translation when the recording has none."},
                    {"name": "template_id", "in": "query", "schema": {"type": "integer"}, "description": "format=text only: one of your transcript templates instead of your default template. 404 with the code template_not_found for an id that is not yours."}
                ],
                "responses": {"200": {"description": "Transcript in requested format"}}
            }
        },
        "/recordings/{id}/summary": {
            "get": {"tags": ["Recordings"], "summary": "Get summary", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "responses": {"200": {"description": "Summary markdown"}}},
            "put": {"tags": ["Recordings"], "summary": "Replace summary", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "requestBody": {"content": {"application/json": {"schema": {"type": "object", "required": ["summary"], "properties": {"summary": {"type": "string"}}}}}}, "responses": {"200": {"description": "Updated"}}}
        },
        "/recordings/{id}/notes": {
            "get": {"tags": ["Recordings"], "summary": "Get notes", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "responses": {"200": {"description": "Notes markdown"}}},
            "put": {"tags": ["Recordings"], "summary": "Replace notes", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "requestBody": {"content": {"application/json": {"schema": {"type": "object", "required": ["notes"], "properties": {"notes": {"type": "string"}}}}}}, "responses": {"200": {"description": "Updated"}}}
        },
        "/recordings/{id}/delete-audio": {
            "post": {"tags": ["Recordings"], "summary": "Delete audio, keep transcript", "description": "Deletes the media file and keeps the transcript, summary and notes. Same permission as deleting the recording. 409 if the audio is already removed or the recording is still processing.", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "responses": {"200": {"description": "Audio removed"}, "403": {"description": "Permission denied"}, "404": {"description": "Recording not found"}, "409": {"description": "Already removed or still processing"}}}
        },
        "/recordings/{id}/status": {
            "get": {"tags": ["Recordings"], "summary": "Get processing status", "description": "status, queue_position and stage as before. For the recording's waiting or running job: processing_stage (queued, converting, assembling, joining, transcribing, titling, summarizing), stage_detail (what the transcription service reports: waiting, preparing, transcribing, aligning, diarizing; or null), progress ({done, total} in chunks, or {fraction} from 0 to 1, or null when no measured number exists), progress_kind (chunks, fraction or null), job_started_at (UTC with a Z, null while the job waits) and cancel_requested. No estimate is reported.", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "responses": {"200": {"description": "Status with queue position, stage and progress"}}}
        },
        "/recordings/{id}/transcribe": {
            "post": {"tags": ["Processing"], "summary": "Queue transcription", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {"language": {"type": "string"}, "min_speakers": {"type": "integer"}, "max_speakers": {"type": "integer"}, "hotwords": {"type": "string", "description": "Connectors that accept hotword biasing route this to their native parameter (WhisperX hotwords, Mistral context_bias, OpenAI prompt, etc.). Connectors that ignore it drop it silently."}, "initial_prompt": {"type": "string", "description": "Free-text context hint. Same per-connector behaviour as hotwords."}, "transcription_model": {"type": "string", "description": "Per-request model override. Validated against the admin-curated visible transcription models. Falls back to the configured default if absent or invalid."}}}}}}, "responses": {"200": {"description": "Job queued"}}}
        },
        "/recordings/{id}/summarize": {
            "post": {"tags": ["Processing"], "summary": "Queue summarization", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {"custom_prompt": {"type": "string"}, "prompt_mode": {"type": "string", "enum": ["replace", "append"], "description": "replace (default): custom_prompt replaces the resolved prompt. append: it is added after the resolved prompt."}, "additional_instructions": {"type": "string", "description": "Added for this run after the prompt that runs."}, "prompt_variables": {"type": "object", "description": "Values for the {{variable}} placeholders; replaces the stored values."}}}}}}, "responses": {"200": {"description": "Job queued"}}}
        },
        "/recordings/{id}/chat": {
            "post": {"tags": ["Chat"], "summary": "Chat about recording", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "requestBody": {"content": {"application/json": {"schema": {"type": "object", "required": ["message"], "properties": {"message": {"type": "string", "maxLength": MAX_QUESTION_CHARS}, "conversation_history": {"type": "array", "description": "Earlier messages, oldest first. The newest 40 (at most 60,000 characters of content together) reach the model; older ones are left out.", "items": {"type": "object", "required": ["role", "content"], "properties": {"role": {"type": "string", "enum": ["user", "assistant"]}, "content": {"type": "string"}}}}}}}}}, "responses": {"200": {"description": "Chat response"}}}
        },
        "/recordings/{id}/events": {
            "get": {"tags": ["Events"], "summary": "Get calendar events", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "responses": {"200": {"description": "List of events"}}}
        },
        "/recordings/{id}/events/ics": {
            "get": {"tags": ["Events"], "summary": "Download events as ICS", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "responses": {"200": {"description": "ICS file", "content": {"text/calendar": {}}}}}
        },
        "/recordings/{id}/audio": {
            "get": {"tags": ["Audio"], "summary": "Download audio", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}, {"name": "download", "in": "query", "schema": {"type": "boolean"}}], "responses": {"200": {"description": "Audio file"}}}
        },
        "/recordings/{id}/tags": {
            "post": {"tags": ["Tags"], "summary": "Add tags to recording", "description": "A group tag shares the recording. On another user's recording it needs admin rights in the group, edit access and re-share permission.", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {"tag_ids": {"type": "array", "items": {"type": "integer"}}}}}}}, "responses": {"200": {"description": "Tags added"}}},
            "put": {"tags": ["Tags"], "summary": "Set recording tags", "description": "Set the recording's visible tags to exactly tag_ids, in that order. Tags the caller cannot see stay on the recording. An unknown or forbidden tag id refuses the whole request.", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "requestBody": {"content": {"application/json": {"schema": {"type": "object", "required": ["tag_ids"], "properties": {"tag_ids": {"type": "array", "items": {"type": "integer"}}}}}}}, "responses": {"200": {"description": "Tags replaced"}, "400": {"description": "Invalid or forbidden tag ids"}, "403": {"description": "Permission denied"}, "404": {"description": "Recording not found"}}}
        },
        "/recordings/{id}/tags/{tag_id}": {
            "delete": {"tags": ["Tags"], "summary": "Remove tag from recording", "description": "Only the owner of the recording removes a group tag that protects it from deletion or sets how long it is kept.", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}, {"name": "tag_id", "in": "path", "required": True, "schema": {"type": "integer"}}], "responses": {"200": {"description": "Tag removed"}}}
        },
        "/recordings/{id}/speakers": {
            "get": {"tags": ["Speakers"], "summary": "Get speakers in recording", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "responses": {"200": {"description": "Speakers with suggestions"}}}
        },
        "/recordings/{id}/speakers/assign": {
            "put": {
                "tags": ["Speakers"],
                "summary": "Assign speaker names to transcription",
                "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "requestBody": {"content": {"application/json": {"schema": {"type": "object", "required": ["speaker_map"], "properties": {"speaker_map": {"type": "object", "description": "Map of speaker labels to names. Values can be: string (name) or object {name, isMe}."}, "regenerate_summary": {"type": "boolean", "default": False, "description": "Queue a new summary. A scoped token also needs the process scope."}}}}}},
                "responses": {"200": {"description": "Speakers assigned"}, "404": {"description": "Recording not found"}, "403": {"description": "Permission denied"}}
            }
        },
        "/recordings/{id}/speakers/identify": {
            "post": {
                "tags": ["Speakers"],
                "summary": "Auto-identify speakers via LLM",
                "description": "Analyzes transcript context to suggest speaker names. Returns suggestions only - does not modify the recording.",
                "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "responses": {"200": {"description": "Speaker identification suggestions"}, "400": {"description": "Transcription not available or unsupported format, or the recording is processing (recording_already_processing)"}}
            }
        },
        "/recordings/batch": {
            "patch": {"tags": ["Batch"], "summary": "Batch update recordings", "description": "Apply the same set of updates to multiple recordings in one call. Supported fields inside `updates`: `is_inbox`, `is_highlighted`, `is_archived`, `add_tag_ids` (array of tag ids to add), `remove_tag_ids` (array of tag ids to remove), `folder_id` (move all to this folder, or null to remove from any folder).", "requestBody": {"content": {"application/json": {"schema": {"type": "object", "required": ["recording_ids", "updates"], "properties": {"recording_ids": {"type": "array", "items": {"type": "integer"}}, "updates": {"type": "object", "properties": {"is_inbox": {"type": "boolean"}, "is_highlighted": {"type": "boolean"}, "is_archived": {"type": "boolean"}, "add_tag_ids": {"type": "array", "items": {"type": "integer"}}, "remove_tag_ids": {"type": "array", "items": {"type": "integer"}}, "folder_id": {"type": "integer", "nullable": True, "description": "Target folder id, or null to remove all selected recordings from their folders. Caller must have access."}}}}}}}}, "responses": {"200": {"description": "Batch results"}, "403": {"description": "No access to target folder"}, "404": {"description": "Target folder not found"}}},
            "delete": {"tags": ["Batch"], "summary": "Batch delete recordings", "requestBody": {"content": {"application/json": {"schema": {"type": "object", "required": ["recording_ids"], "properties": {"recording_ids": {"type": "array", "maxItems": MAX_BATCH_DELETE, "items": {"type": "integer"}}}}}}}, "responses": {"200": {"description": "Batch results"}, "400": {"description": f"More than {MAX_BATCH_DELETE} recordings (bulk_delete_limit)"}}}
        },
        "/recordings/batch/transcribe": {
            "post": {"tags": ["Batch"], "summary": "Batch queue transcriptions", "description": f"At most {MAX_BATCH_REPROCESS} recordings per request. Each recording needs edit access and must not be processing or waiting to be processed.", "requestBody": {"content": {"application/json": {"schema": {"type": "object", "required": ["recording_ids"], "properties": {"recording_ids": {"type": "array", "maxItems": MAX_BATCH_REPROCESS, "items": {"type": "integer"}}}}}}}, "responses": {"200": {"description": "Batch results; a refused recording has success false and its code"}, "400": {"description": f"More than {MAX_BATCH_REPROCESS} recordings (bulk_reprocess_limit)"}}}
        },
        "/recordings/upload": {
            "post": {
                "tags": ["Recordings"],
                "summary": "Upload a recording (multipart form-data) and queue transcription",
                "requestBody": {
                    "content": {
                        "multipart/form-data": {
                            "schema": {
                                "type": "object",
                                "required": ["file"],
                                "properties": {
                                    "file": {"type": "string", "format": "binary"},
                                    "notes": {"type": "string"},
                                    "title": {"type": "string"},
                                    "meeting_date": {"type": "string", "format": "date-time"},
                                    "file_last_modified": {"type": "string"},
                                    "language": {"type": "string"},
                                    "min_speakers": {"type": "integer"},
                                    "max_speakers": {"type": "integer"},
                                    "hotwords": {"type": "string"},
                                    "initial_prompt": {"type": "string"},
                                    "transcription_model": {"type": "string"},
                                    "prompt_variables": {"type": "string", "description": "JSON object of {variable_name: value} substituted into {{name}} placeholders in the summary prompt"},
                                    "folder_id": {"type": "integer"},
                                    "tag_id": {"type": "integer"},
                                    "tag_ids[0]": {"type": "integer"},
                                    "tag_ids[1]": {"type": "integer"},
                                    "keep_audio_only": {"type": "boolean", "description": "If true, the server discards the video stream and stores only the extracted audio. Allows uploads up to max_audio_only_video_size_mb (vs max_file_size_mb) for video files, as long as the extracted audio still fits the regular limit."},
                                    "allow_duplicate": {"type": "boolean", "description": "Used only while the System Setting replay_duplicate_uploads is on. If true, the file is stored as a new recording although the user already has a recording of the same bytes and kept span, and the response includes duplicate_warning. While the setting is off (the default), every upload is stored and this field changes nothing."},
                                    "trim_start": {"type": "integer", "description": "Optional whole second to keep from. Absent, blank, or 0 with no earlier end keeps the start of the file. The cut runs in the conversion after this response."},
                                    "trim_end": {"type": "integer", "description": "Optional whole second to keep through. Absent, blank, or at or beyond the file duration keeps through the real end."}
                                }
                            }
                        }
                    }
                },
                "responses": {"202": {"description": "Upload accepted and queued. A file the user already has (same bytes and kept span) is stored again with duplicate_warning. With the System Setting replay_duplicate_uploads on, the earlier recording is returned instead, with duplicate_replay true and duplicate_of set to its id, unless allow_duplicate is true, the earlier recording failed, is archived or has no audio, or the upload names a transcription option (language, min_speakers, max_speakers, hotwords, initial_prompt, transcription_model, prompt_variables, keep_audio_only) with another value. A replay stores no field of the second upload; ignored lists the tags, the folder and the fields it sent. idempotent_replay is set only when the idempotency_key matched (200)."}, "400": {"description": "Invalid parameters (code invalid_trim_range, or trim_too_short for a kept span under one second), or a file that cannot be ingested (code empty_file or audio_decode_failed). A trim sent with a duration that cannot be read is audio_decode_failed."}, "507": {"description": "The upload would exceed the user's storage quota (code storage_quota_exceeded, with used_bytes, quota_bytes and file_bytes). The quota judges the uploaded file, not the kept span."}}
            }
        },
        "/integrations/asr-voice-recorder/upload": {
            "post": {
                "tags": ["Integrations"],
                "summary": "Receive a completed ASR Voice Recorder recording",
                "description": (
                    "Accepts ASR Voice Recorder's multipart webhook format and queues the "
                    "recording through Speakr's normal transcription pipeline. It also accepts "
                    "ASR's authenticated, fileless connection test without creating a recording. "
                    "The required `secret` field must contain a personal Speakr API token. Session "
                    "cookies and the API's normal authentication headers do not authenticate this endpoint."
                ),
                "security": [],
                "requestBody": {
                    "required": True,
                    "content": {
                        "multipart/form-data": {
                            "schema": {
                                "type": "object",
                                "required": ["secret"],
                                "properties": {
                                    "file": {"type": "string", "format": "binary", "description": "Required for a completed recording upload; omitted by ASR's connection test"},
                                    "file_name": {"type": "string", "description": "Optional original filename override"},
                                    "secret": {"type": "string", "format": "password", "writeOnly": True, "description": "A personal Speakr API token"},
                                    "date": {"type": "integer", "format": "int64", "description": "Recording time as Unix epoch seconds or milliseconds"},
                                    "duration": {"type": "number", "description": "Accepted for ASR compatibility but ignored; Speakr measures the media duration"},
                                    "note": {"type": "string", "description": "Stored as the recording notes"},
                                    "trim_start": {"type": "integer", "description": "Optional whole second to keep from. A repeat is the same recording only when the bytes and this kept span match."},
                                    "trim_end": {"type": "integer", "description": "Optional whole second to keep through. A repeat is the same recording only when the bytes and this kept span match."},
                                },
                            }
                        }
                    },
                },
                "responses": {
                    "200": {"description": "Connection test passed, recording accepted, or an idempotent retry matched an existing recording"},
                    "400": {"description": "Upload metadata was provided without a file, the multipart request is invalid, or the file cannot be ingested (code empty_file or audio_decode_failed)"},
                    "401": {"description": "Missing, invalid, expired, or revoked API token"},
                    "413": {"description": "Upload exceeds the configured size limit"},
                    "429": {"description": "Too many upload attempts"},
                    "500": {"description": "Upload or queueing failed"},
                },
            }
        },
        "/tags": {
            "get": {"tags": ["Tags"], "summary": "List tags", "responses": {"200": {"description": "List of tags"}}},
            "post": {"tags": ["Tags"], "summary": "Create tag", "requestBody": {"content": {"application/json": {"schema": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}, "color": {"type": "string"}, "custom_prompt": {"type": "string"}, "title_prompt": {"type": "string"}, "default_language": {"type": "string"}, "default_min_speakers": {"type": "integer"}, "default_max_speakers": {"type": "integer"}, "default_hotwords": {"type": "string"}, "default_initial_prompt": {"type": "string"}, "default_transcription_model": {"type": "string"}, "retention_days": {"type": "integer", "nullable": True}, "protect_from_deletion": {"type": "boolean"}, "is_auto_process": {"type": "boolean"}}}}}}, "responses": {"201": {"description": "Tag created"}}}
        },
        "/tags/{id}": {
            "put": {"tags": ["Tags"], "summary": "Update tag", "description": "After a change of group_id, auto_share_on_apply or share_with_group_lead, the recordings that carry the tag are shared as the new values say, as in the web app. A change that creates shares requires the share scope.", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {"name": {"type": "string"}, "color": {"type": "string"}, "custom_prompt": {"type": "string"}, "title_prompt": {"type": "string"}, "group_id": {"type": "integer", "nullable": True, "description": "Group of the tag; null for a personal tag. Only an admin of the new group can set it. On another user's recording, a change to a group needs edit access and re-share permission."}, "auto_share_on_apply": {"type": "boolean", "description": "Group tags only: share the tagged recordings with every group member"}, "share_with_group_lead": {"type": "boolean", "description": "Group tags only: share the tagged recordings with the group admins"}, "default_language": {"type": "string"}, "default_min_speakers": {"type": "integer"}, "default_max_speakers": {"type": "integer"}, "default_hotwords": {"type": "string"}, "default_initial_prompt": {"type": "string"}, "default_transcription_model": {"type": "string"}, "retention_days": {"type": "integer", "nullable": True}, "protect_from_deletion": {"type": "boolean"}, "is_auto_process": {"type": "boolean"}}}}}}, "responses": {"200": {"description": "Tag updated"}, "403": {"description": "Not an admin of the new group, a recording that does not allow the group tag, or a token without the share scope for a change that creates shares"}}},
            "delete": {"tags": ["Tags"], "summary": "Delete tag", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "responses": {"200": {"description": "Tag deleted"}}}
        },
        "/folders": {
            "get": {"tags": ["Folders"], "summary": "List folders", "responses": {"200": {"description": "Array of folders the user can access", "content": {"application/json": {"schema": {"type": "array", "items": {"$ref": "#/components/schemas/Folder"}}}}}}},
            "post": {"tags": ["Folders"], "summary": "Create folder", "requestBody": {"content": {"application/json": {"schema": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}, "color": {"type": "string"}, "group_id": {"type": "integer", "nullable": True}, "parent_id": {"type": "integer", "nullable": True}, "custom_prompt": {"type": "string"}, "title_prompt": {"type": "string"}, "default_language": {"type": "string"}, "default_min_speakers": {"type": "integer"}, "default_max_speakers": {"type": "integer"}, "default_hotwords": {"type": "string"}, "default_initial_prompt": {"type": "string"}, "default_transcription_model": {"type": "string"}, "retention_days": {"type": "integer"}}}}}}, "responses": {"201": {"description": "Folder created"}}}
        },
        "/folders/{id}": {
            "get": {"tags": ["Folders"], "summary": "Get folder", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "responses": {"200": {"description": "Folder", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Folder"}}}}}},
            "patch": {"tags": ["Folders"], "summary": "Update folder", "description": "Also accepted as PUT. After a change of group_id, auto_share_on_apply or share_with_group_lead, the recordings in the folder are shared as the new values say, as in the web app. A change that creates shares requires the share scope.", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {"name": {"type": "string"}, "color": {"type": "string"}, "parent_id": {"type": "integer", "nullable": True}, "group_id": {"type": "integer", "nullable": True, "description": "Group of the folder; null for a personal folder. Only an admin of the new group can set it; a folder with subfolders keeps its group. On another user's recording, a change to a group needs edit access and re-share permission."}, "auto_share_on_apply": {"type": "boolean", "description": "Group folders only: share the recordings in the folder with every group member"}, "share_with_group_lead": {"type": "boolean", "description": "Group folders only: share the recordings in the folder with the group admins"}, "custom_prompt": {"type": "string"}, "title_prompt": {"type": "string"}, "default_language": {"type": "string"}, "default_min_speakers": {"type": "integer"}, "default_max_speakers": {"type": "integer"}, "default_hotwords": {"type": "string"}, "default_initial_prompt": {"type": "string"}, "default_transcription_model": {"type": "string"}, "retention_days": {"type": "integer"}}}}}}, "responses": {"200": {"description": "Folder updated"}}},
            "put": {"tags": ["Folders"], "summary": "Update folder (PUT alias)", "description": "Same as PATCH /folders/{id}.", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {"name": {"type": "string"}, "color": {"type": "string"}, "parent_id": {"type": "integer", "nullable": True}, "group_id": {"type": "integer", "nullable": True}, "auto_share_on_apply": {"type": "boolean"}, "share_with_group_lead": {"type": "boolean"}, "custom_prompt": {"type": "string"}, "title_prompt": {"type": "string"}, "default_language": {"type": "string"}, "default_min_speakers": {"type": "integer"}, "default_max_speakers": {"type": "integer"}, "default_hotwords": {"type": "string"}, "default_initial_prompt": {"type": "string"}, "default_transcription_model": {"type": "string"}, "retention_days": {"type": "integer"}}}}}}, "responses": {"200": {"description": "Folder updated"}}},
            "delete": {"tags": ["Folders"], "summary": "Delete folder", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "responses": {"200": {"description": "Folder deleted"}}}
        },
        "/transcription": {
            "get": {
                "tags": ["Transcription"],
                "summary": "Discover the active transcription connector and its accepted models",
                "description": "Returns the active connector name, a map of capability flags, the admin-curated model list, and the configured default model. Use this to drive client UIs and to know which values are valid for the `transcription_model` override on /recordings/{id}/transcribe and /recordings/upload.",
                "responses": {
                    "200": {
                        "description": "Connector info",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "connector": {"type": "string", "nullable": True, "description": "Active connector name (e.g. asr_endpoint, openai_transcribe, mistral, vibevoice)"},
                                        "capabilities": {
                                            "type": "object",
                                            "description": "Boolean flags indicating which optional fields the connector accepts",
                                            "properties": {
                                                "diarization": {"type": "boolean"},
                                                "speaker_count_control": {"type": "boolean"},
                                                "hotwords": {"type": "boolean"},
                                                "initial_prompt": {"type": "boolean"},
                                                "timestamps": {"type": "boolean"},
                                                "language_detection": {"type": "boolean"},
                                                "chunking": {"type": "boolean"}
                                            }
                                        },
                                        "models": {
                                            "type": "array",
                                            "description": "Transcription models the admin has marked visible to users (the profiles in asr_config_json)",
                                            "items": {
                                                "type": "object",
                                                "properties": {
                                                    "value": {"type": "string"},
                                                    "label": {"type": "string"}
                                                }
                                            }
                                        },
                                        "default_model": {"type": "string", "nullable": True}
                                    }
                                }
                            }
                        }
                    }
                }
            }
        },
        "/speakers": {
            "get": {"tags": ["Speakers"], "summary": "List speakers", "responses": {"200": {"description": "List of speakers"}}},
            "post": {"tags": ["Speakers"], "summary": "Create speaker", "requestBody": {"content": {"application/json": {"schema": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}}}}}}, "responses": {"201": {"description": "Speaker created"}}}
        },
        "/speakers/identify": {
            "post": {
                "tags": ["Speakers"],
                "summary": "Identify voices",
                "description": "Compares voice embeddings that the client computed with the voice profiles of the "
                               "token's owner and returns, for each embedding, the saved speaker that matches. "
                               "Voice profiles are never returned. Needs a token whose scope list names voice: a "
                               "full-access token, an SSO access token and a browser session are refused. Off "
                               "unless the administrator turns on enable_voice_identify and gives the account the "
                               "permission. Refused over plain http except from the server itself. Embeddings "
                               "must come from the embedding model of the transcription backend that Speakr "
                               "uses. Submitted embeddings are not stored.",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {
                    "type": "object", "required": ["embeddings"],
                    "properties": {
                        "embeddings": {
                            "type": "object", "minProperties": 1, "maxProperties": 16,
                            "description": "Up to 16 embeddings, each under a key the client chooses (at most "
                                           "64 characters). All have the same length.",
                            "additionalProperties": {"type": "array", "items": {"type": "number"},
                                                     "minItems": 1, "maxItems": 4096}},
                        "dimension": {"type": "integer",
                                      "description": "Optional. The dimension the client expects the embedding "
                                                     "space to have; another value gives 409."},
                        "space_id": {"type": "integer",
                                     "description": "Optional. The space_id of an earlier answer; 409 when the "
                                                    "server has moved to another embedding space since."}}}}}},
                "responses": {
                    "200": {"description": "One entry per submitted key: the matching speaker, or null. No "
                                           "similarity is returned.",
                            "content": {"application/json": {"schema": {
                                "type": "object",
                                "properties": {
                                    "space_id": {"type": "integer", "nullable": True},
                                    "dimension": {"type": "integer"},
                                    "matches": {"type": "object", "additionalProperties": {
                                        "type": "object", "nullable": True,
                                        "properties": {"speaker_id": {"type": "integer"},
                                                       "name": {"type": "string"}}}}}}}}},
                    "400": {"description": "Malformed input: voice_embeddings_required, "
                                           "voice_too_many_embeddings, voice_embedding_invalid or "
                                           "field_out_of_range",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}},
                    "403": {"description": "insufficient_scope, voice_token_required, "
                                           "voice_identify_disabled or voice_identify_not_permitted",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}},
                    "409": {"description": "voice_space_mismatch: an embedding has another dimension than the "
                                           "embedding space in use, or the request names another space",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}},
                    "429": {"description": "token_rate_limit_exceeded or account_rate_limit_exceeded",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}}}}
        },
        "/speakers/{id}": {
            "put": {"tags": ["Speakers"], "summary": "Update speaker", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {"name": {"type": "string"}}}}}}, "responses": {"200": {"description": "Speaker updated"}}},
            "delete": {"tags": ["Speakers"], "summary": "Delete speaker", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "responses": {"200": {"description": "Speaker deleted"}}}
        },
        "/settings/auto-summarization": {
            "put": {
                "tags": ["Settings"],
                "summary": "Toggle auto-summarization",
                "description": "Enable or disable auto-summarization for the current user.",
                "requestBody": {"content": {"application/json": {"schema": {"type": "object", "required": ["enabled"], "properties": {"enabled": {"type": "boolean"}}}}}},
                "responses": {"200": {"description": "Setting updated"}}
            }
        },
        "/recordings/{id}/external-refs": {
            "get": {
                "tags": ["Recordings"],
                "summary": "List your external references on a recording",
                "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "responses": {
                    "200": {"description": "External references", "content": {"application/json": {"schema": {
                        "type": "object",
                        "properties": {"external_refs": {"type": "array", "items": {"$ref": "#/components/schemas/ExternalRef"}}}}}}},
                    "404": {"description": "Recording not found"}
                }
            },
            "post": {
                "tags": ["Recordings"],
                "summary": "Add an external reference",
                "description": "Adds one reference. An existing reference with the same system, kind and ref is returned with 200.",
                "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ExternalRefInput"}}}},
                "responses": {
                    "200": {"description": "Existing reference returned", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ExternalRef"}}}},
                    "201": {"description": "Reference created", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ExternalRef"}}}},
                    "400": {"description": "Invalid reference"},
                    "403": {"description": "Permission denied"},
                    "404": {"description": "Recording not found"},
                    "409": {"description": "Reference limit reached"}
                }
            },
            "put": {
                "tags": ["Recordings"],
                "summary": "Replace your external references for one system",
                "parameters": [
                    {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}},
                    {"name": "system", "in": "query", "required": True, "schema": {"type": "string"}}
                ],
                "requestBody": {"required": True, "content": {"application/json": {"schema": {
                    "type": "object", "required": ["external_refs"],
                    "properties": {"external_refs": {"type": "array", "items": {"$ref": "#/components/schemas/ExternalRefInput"}}}}}}},
                "responses": {
                    "200": {"description": "References replaced", "content": {"application/json": {"schema": {
                        "type": "object",
                        "properties": {"external_refs": {"type": "array", "items": {"$ref": "#/components/schemas/ExternalRef"}}}}}}},
                    "400": {"description": "Invalid reference or system"},
                    "403": {"description": "Permission denied"},
                    "404": {"description": "Recording not found"},
                    "409": {"description": "Reference limit reached"}
                }
            }
        },
        "/recordings/{id}/external-refs/{ref_id}": {
            "delete": {
                "tags": ["Recordings"],
                "summary": "Delete an external reference",
                "parameters": [
                    {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}},
                    {"name": "ref_id", "in": "path", "required": True, "schema": {"type": "integer"}}
                ],
                "responses": {
                    "204": {"description": "Reference deleted"},
                    "403": {"description": "Permission denied"},
                    "404": {"description": "Recording or reference not found"}
                }
            }
        },
        "/recordings/{id}/share": {
            "post": {
                "tags": ["Shares"],
                "summary": "Create or reuse a public share link",
                "description": "Only the recording's owner can create a link. Without force_new, the newest link is reused. expires_in_days applies only when a new link is created.",
                "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "requestBody": {"content": {"application/json": {"schema": {
                    "type": "object",
                    "properties": {
                        "share_summary": {"type": "boolean", "default": True},
                        "share_notes": {"type": "boolean", "default": False},
                        "share_attachments": {"type": "boolean", "default": False, "description": "Include current and future attachments when permitted by the administrator."},
                        "force_new": {"type": "boolean", "default": False},
                        "update_existing": {"type": "boolean", "default": False},
                        "expires_in_days": {"type": "integer", "minimum": 1, "maximum": 3650, "nullable": True}
                    }}}}},
                "responses": {
                    "200": {"description": "Existing link returned"},
                    "201": {"description": "Link created"},
                    "400": {"description": "Invalid flag or expiration"},
                    "403": {"description": "Public sharing disabled, not permitted, or HTTPS required"},
                    "404": {"description": "Recording not found"}
                }
            }
        },
        "/recordings/{id}/shares": {
            "get": {
                "tags": ["Shares"],
                "summary": "List your public share links of a recording",
                "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "responses": {
                    "200": {"description": "Share links", "content": {"application/json": {"schema": {
                        "type": "object",
                        "properties": {"shares": {"type": "array", "items": {"$ref": "#/components/schemas/Share"}}}}}}},
                    "404": {"description": "Recording not found"}
                }
            }
        },
        "/shares/{share_id}": {
            "delete": {
                "tags": ["Shares"],
                "summary": "Revoke a public share link",
                "parameters": [{"name": "share_id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "responses": {
                    "204": {"description": "Share link revoked"},
                    "404": {"description": "Share link not found"}
                }
            }
        },
        "/recordings/{id}/regenerate_title": {
            "post": {
                "tags": ["Processing"],
                "summary": "Regenerate the automatic title",
                "description": "Uses the stored transcript and the same title step as processing. Requires edit access.",
                "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "responses": {
                    "200": {"description": "Title regenerated", "content": {"application/json": {"schema": {
                        "type": "object",
                        "properties": {
                            "success": {"type": "boolean"},
                            "title": {"type": "string"},
                            "recording": {"$ref": "#/components/schemas/Recording"}
                        }}}}},
                    "400": {"description": "No usable transcript for a title, or the recording is processing (recording_already_processing)"},
                    "403": {"description": "Permission denied"},
                    "404": {"description": "Recording not found"},
                    "500": {"description": "Title generation failed"},
                    "503": {"description": "Text model not configured"}
                }
            }
        },
        "/inquire": {
            "post": {
                "tags": ["Inquire"],
                "summary": "Ask a question across recordings",
                "description": "Uses semantic search and, when enabled, the Inquire agent.",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {
                    "type": "object", "required": ["question"],
                    "properties": {
                        "question": {"type": "string", "maxLength": 10000},
                        "filters": {"type": "object"},
                        "scope": {"type": "string", "enum": ["own", "shared", "all"], "default": "own"},
                        "mode": {"type": "string", "enum": ["rag", "agent", "auto"], "default": "auto"},
                        "stream": {"type": "boolean", "default": False},
                        "history": {"type": "array", "items": {"type": "object"}}
                    }}}}},
                "responses": {
                    "200": {"description": "Answer or server-sent event stream", "content": {
                        "application/json": {"schema": {"type": "object"}},
                        "text/event-stream": {"schema": {"type": "string"}}}},
                    "400": {"description": "Invalid question, filters or mode"},
                    "403": {"description": "Inquire or the agent is disabled"},
                    "502": {"description": "Inquire failed, for example when no chat model is configured"}
                }
            }
        },
        "/webhooks": {
            "get": {
                "tags": ["Webhooks"],
                "summary": "List webhooks",
                "responses": {"200": {"description": "Webhooks and subscription metadata", "content": {"application/json": {"schema": {
                    "type": "object",
                    "properties": {
                        "webhooks": {"type": "array", "items": {"$ref": "#/components/schemas/Webhook"}},
                        "event_types": {"type": "array", "items": {"type": "string"}},
                        "max_per_user": {"type": "integer"}
                    }}}}}}
            },
            "post": {
                "tags": ["Webhooks"],
                "summary": "Create a webhook",
                "description": "The signing secret is returned once in this response.",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {
                    "type": "object", "required": ["name", "url", "events"],
                    "properties": {
                        "name": {"type": "string", "maxLength": 100},
                        "url": {"type": "string", "maxLength": 500},
                        "events": {"type": "array", "items": {"type": "string"}},
                        "allow_http": {"type": "boolean", "default": False},
                        "enabled": {"type": "boolean", "default": True},
                        "include_shared": {"type": "boolean", "default": False}
                    }}}}},
                "responses": {
                    "201": {"description": "Webhook created", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Webhook"}}}},
                    "400": {"description": "Invalid name, URL or event list"},
                    "409": {"description": "Webhook limit reached"}
                }
            }
        },
        "/webhooks/{webhook_id}": {
            "get": {
                "tags": ["Webhooks"],
                "summary": "Get a webhook",
                "parameters": [{"name": "webhook_id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "responses": {
                    "200": {"description": "Webhook", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Webhook"}}}},
                    "404": {"description": "Webhook not found"}
                }
            },
            "patch": {
                "tags": ["Webhooks"],
                "summary": "Update a webhook",
                "parameters": [{"name": "webhook_id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "requestBody": {"content": {"application/json": {"schema": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "maxLength": 100},
                        "url": {"type": "string", "maxLength": 500},
                        "events": {"type": "array", "items": {"type": "string"}},
                        "allow_http": {"type": "boolean"},
                        "enabled": {"type": "boolean"},
                        "include_shared": {"type": "boolean"}
                    }}}}},
                "responses": {
                    "200": {"description": "Webhook updated", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Webhook"}}}},
                    "400": {"description": "Invalid field"},
                    "404": {"description": "Webhook not found"}
                }
            },
            "delete": {
                "tags": ["Webhooks"],
                "summary": "Delete a webhook",
                "parameters": [{"name": "webhook_id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "responses": {
                    "204": {"description": "Webhook deleted"},
                    "404": {"description": "Webhook not found"}
                }
            }
        },
        "/webhooks/{webhook_id}/rotate-secret": {
            "post": {
                "tags": ["Webhooks"],
                "summary": "Rotate a webhook signing secret",
                "description": "The new secret is returned once. The previous secret stays valid for the configured grace period.",
                "parameters": [{"name": "webhook_id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "responses": {
                    "200": {"description": "Secret rotated", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Webhook"}}}},
                    "404": {"description": "Webhook not found"}
                }
            }
        },
        "/webhooks/{webhook_id}/test": {
            "post": {
                "tags": ["Webhooks"],
                "summary": "Queue a test delivery",
                "parameters": [{"name": "webhook_id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                "responses": {
                    "202": {"description": "Test delivery queued", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/WebhookDelivery"}}}},
                    "404": {"description": "Webhook not found"},
                    "409": {"description": "Webhook disabled"}
                }
            }
        },
        "/webhooks/{webhook_id}/deliveries": {
            "get": {
                "tags": ["Webhooks"],
                "summary": "List recent deliveries",
                "parameters": [
                    {"name": "webhook_id", "in": "path", "required": True, "schema": {"type": "integer"}},
                    {"name": "limit", "in": "query", "schema": {"type": "integer", "default": 50, "minimum": 1, "maximum": 200}}
                ],
                "responses": {
                    "200": {"description": "Recent deliveries", "content": {"application/json": {"schema": {
                        "type": "object",
                        "properties": {
                            "deliveries": {"type": "array", "items": {"$ref": "#/components/schemas/WebhookDelivery"}},
                            "limit": {"type": "integer"}
                        }}}}},
                    "404": {"description": "Webhook not found"}
                }
            }
        },
        "/webhooks/{webhook_id}/deliveries/{delivery_id}": {
            "get": {
                "tags": ["Webhooks"],
                "summary": "Get a delivery with its payload",
                "parameters": [
                    {"name": "webhook_id", "in": "path", "required": True, "schema": {"type": "integer"}},
                    {"name": "delivery_id", "in": "path", "required": True, "schema": {"type": "integer"}}
                ],
                "responses": {
                    "200": {"description": "Delivery", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/WebhookDelivery"}}}},
                    "404": {"description": "Webhook or delivery not found"}
                }
            }
        },
        "/webhooks/{webhook_id}/deliveries/{delivery_id}/replay": {
            "post": {
                "tags": ["Webhooks"],
                "summary": "Replay a delivery",
                "parameters": [
                    {"name": "webhook_id", "in": "path", "required": True, "schema": {"type": "integer"}},
                    {"name": "delivery_id", "in": "path", "required": True, "schema": {"type": "integer"}}
                ],
                "responses": {
                    "202": {"description": "Replay queued", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/WebhookDelivery"}}}},
                    "404": {"description": "Webhook or delivery not found"}
                }
            }
        }
    },
    "tags": [
        {"name": "Stats", "description": "System statistics for dashboards"},
        {"name": "Recordings", "description": "Recording CRUD operations"},
        {"name": "Processing", "description": "Transcription and summarization"},
        {"name": "Chat", "description": "Chat with recordings"},
        {"name": "Events", "description": "Calendar events"},
        {"name": "Audio", "description": "Audio file operations"},
        {"name": "Tags", "description": "Tag management"},
        {"name": "Folders", "description": "Folder management"},
        {"name": "Transcription", "description": "Transcription connector and model discovery"},
        {"name": "Speakers", "description": "Speaker management"},
        {"name": "Batch", "description": "Batch operations"},
        {"name": "Settings", "description": "User settings"},
        {"name": "Shares", "description": "Public share links"},
        {"name": "Webhooks", "description": "Webhook endpoints and deliveries"},
        {"name": "Inquire", "description": "Semantic search across recordings"},
        {"name": "Tokens", "description": "Token introspection and instance capabilities"}
    ]
}


# Security requirements without the deprecated ?token= scheme, for operations
# on methods other than GET and HEAD (#500).
_HEADER_SECURITY = [{"bearerAuth": []}, {"apiKeyHeader": []}]


def _openapi_with_scopes():
    """OPENAPI_SPEC with x-required-scopes on every operation, read from the
    routes' require_scope marks so the document cannot drift from the code.

    Every operation also gets an operationId (#443), which tools that turn
    an OpenAPI document into LLM tools (Open WebUI, for one) require. It is
    the view function's name, with the method appended when one function
    serves several methods, so it stays the same across releases unless the
    function is renamed."""
    import copy
    import re
    from flask import current_app
    spec = copy.deepcopy(OPENAPI_SPEC)
    norm = lambda path: re.sub(r'<[^>]+>|\{[^}]+\}', '{}', path)
    by_route = {}
    view_names = {}
    for rule in current_app.url_map.iter_rules():
        if not rule.rule.startswith('/api/v1/'):
            continue
        name = rule.endpoint.rsplit('.', 1)[-1]
        methods = rule.methods - {'HEAD', 'OPTIONS'}
        for method in methods:
            view_names[(norm(rule.rule[len('/api/v1'):]), method.lower())] = (name, len(methods) > 1)
        view = current_app.view_functions.get(rule.endpoint)
        scopes = getattr(view, '_required_scopes', None)
        if scopes is None:
            continue
        for method in methods:
            by_route[(norm(rule.rule[len('/api/v1'):]), method.lower())] = sorted(scopes)
    used_ids = set()
    for path, operations in spec.get('paths', {}).items():
        for method, operation in operations.items():
            if not isinstance(operation, dict):
                continue
            scopes = by_route.get((norm(path), method))
            if scopes is not None:
                operation['x-required-scopes'] = scopes
            if method not in ('get', 'head') and 'security' not in operation:
                # ?token= is accepted only on GET and HEAD (#500).
                operation['security'] = _HEADER_SECURITY
            if 'operationId' not in operation:
                name, shared = view_names.get(
                    (norm(path), method),
                    (re.sub(r'\W+', '_', path).strip('_'), True))
                op_id = f'{name}_{method}' if shared else name
                while op_id in used_ids:
                    op_id += '_'
                operation['operationId'] = op_id
            used_ids.add(operation['operationId'])
    return spec


def _limit_to_scopes(spec, scopes):
    """Drop the operations a token with these scopes cannot call (#526).

    A tool built from the document (Open WebUI, for one) then offers only
    what the token can do. An operation with no x-required-scopes is refused
    for every scoped token, so it is dropped too."""
    for path in list(spec.get('paths', {})):
        operations = spec['paths'][path]
        for method in list(operations):
            operation = operations[method]
            if not isinstance(operation, dict):
                continue
            required = operation.get('x-required-scopes')
            if required is None or not set(required) <= scopes:
                del operations[method]
        if not any(isinstance(op, dict) for op in operations.values()):
            del spec['paths'][path]
    return spec


@api_v1_bp.route('/openapi.json', methods=['GET'])
@require_scope('read')
def get_openapi_spec():
    """Return OpenAPI specification.

    Fetched with a scoped token, the document lists only the operations that
    token may call. Full tokens and browser sessions get every operation."""
    from src.utils.token_auth import current_api_token
    spec = _openapi_with_scopes()
    api_token = current_api_token()
    if api_token is not None and api_token.scope_set is not None:
        spec = _limit_to_scopes(spec, api_token.scope_set)
    return jsonify(spec)


@api_v1_bp.route('/docs', methods=['GET'])
@require_scope('read')
def get_docs():
    """Serve Swagger UI documentation.

    Assets are served from Speakr's own vendored copy (static/vendor) rather than
    a public CDN so the page works under the default Content-Security-Policy
    (script-src/style-src 'self') without any per-route CSP relaxation.
    """
    from flask import Response, url_for
    css_url = url_for('static', filename='vendor/css/swagger-ui.css')
    bundle_url = url_for('static', filename='vendor/js/swagger-ui-bundle.js')
    html = f'''<!DOCTYPE html>
<html>
<head>
    <title>Speakr API v1 Documentation</title>
    <link rel="stylesheet" href="{css_url}" />
</head>
<body>
    <div id="swagger-ui"></div>
    <script src="{bundle_url}"></script>
    <script>
        SwaggerUIBundle({{
            url: "/api/v1/openapi.json",
            dom_id: '#swagger-ui',
            presets: [SwaggerUIBundle.presets.apis, SwaggerUIBundle.SwaggerUIStandalonePreset],
            layout: "BaseLayout",
            persistAuthorization: true
        }});
    </script>
</body>
</html>'''
    return Response(html, mimetype='text/html')


# =============================================================================
# Stats Endpoint (Homepage Widget Compatible)
# =============================================================================

@api_v1_bp.route('/stats', methods=['GET'])
@require_scope('read')
@login_required
def get_stats():
    """
    Get system/user statistics for dashboard widgets.

    Query params:
        scope: 'user' (default) or 'all' (admin only)

    Returns JSON compatible with gethomepage.dev custom API widget:
    {
        "recordings": {"total": N, "completed": N, "processing": N, "pending": N, "failed": N},
            (pending: PENDING or QUEUED; processing: STITCHING, PROCESSING or SUMMARIZING)
        "storage": {"used_bytes": N, "used_human": "X.X GB"},
        "queue": {"jobs_queued": N, "jobs_processing": N},
        "tokens": {"used_this_month": N, "budget": N, "percentage": N},
        "transcription": {"used_this_month_seconds": N, "used_this_month_minutes": N, "budget_seconds": N, "budget_minutes": N, "percentage": N, "estimated_cost": N},
        "activity": {"recordings_today": N, "last_transcription": "ISO datetime"}
    }
    """
    scope = request.args.get('scope', 'user')

    # Admin-only for global stats
    if scope == 'all' and not current_user.is_admin:
        return jsonify(api_error('global_stats_admin_only')), 403

    # Build query filters based on scope
    if scope == 'user':
        recording_filter = owned_condition(current_user)
        job_filter = ProcessingJob.user_id == current_user.id
        user_id_for_tokens = current_user.id
    else:
        recording_filter = True  # No filter = all recordings
        job_filter = True
        user_id_for_tokens = None  # Will aggregate all users

    # Single aggregate query for recording status counts, storage, today count, and last completion
    from src.services.storage_quota import storage_total
    today_start = datetime.combine(date.today(), datetime.min.time())
    rec_stats = db.session.query(
        db.func.count(Recording.id),
        db.func.coalesce(db.func.sum(db.case((Recording.status == 'COMPLETED', 1), else_=0)), 0),
        db.func.coalesce(db.func.sum(db.case((Recording.status.in_(RUNNING_STATUSES), 1), else_=0)), 0),
        db.func.coalesce(db.func.sum(db.case((Recording.status.in_(WAITING_STATUSES), 1), else_=0)), 0),
        db.func.coalesce(db.func.sum(db.case((Recording.status == 'FAILED', 1), else_=0)), 0),
        storage_total(),
        db.func.coalesce(db.func.sum(db.case((Recording.created_at >= today_start, 1), else_=0)), 0),
        db.func.max(db.case((Recording.status == 'COMPLETED', Recording.completed_at), else_=None)),
    ).filter(recording_filter).one()
    total = int(rec_stats[0] or 0)
    completed = int(rec_stats[1] or 0)
    processing = int(rec_stats[2] or 0)
    pending = int(rec_stats[3] or 0)
    failed = int(rec_stats[4] or 0)
    storage_bytes = int(rec_stats[5] or 0)
    recordings_today = int(rec_stats[6] or 0)
    last_completed_at = rec_stats[7]

    # Single aggregate query for queue status
    job_counts = dict(
        db.session.query(ProcessingJob.status, db.func.count(ProcessingJob.id))
        .filter(job_filter, ProcessingJob.status.in_(('queued', 'processing')))
        .group_by(ProcessingJob.status)
        .all()
    )
    jobs_queued = int(job_counts.get('queued', 0))
    jobs_processing = int(job_counts.get('processing', 0))

    # Token and transcription usage this month (src/services/budget.py)
    if user_id_for_tokens:
        summary = usage_summary(db.session.get(User, user_id_for_tokens))
        tokens, transcription = summary['tokens'], summary['transcription']
        tokens_data = {
            'used_this_month': tokens['used'],
            'budget': tokens['limit'],
            'percentage': tokens['percentage'],
        }
        transcription_data = {
            'used_this_month_seconds': transcription['used'],
            'used_this_month_minutes': transcription['used_minutes'],
            'budget_seconds': transcription['limit'],
            'budget_minutes': transcription['limit_minutes'],
            'percentage': transcription['percentage'],
            'estimated_cost': round(transcription['cost'], 4),
        }
    else:
        # Every user (admin scope): totals, no budget
        site = site_usage()
        tokens_data = {'used_this_month': site['tokens'], 'budget': None, 'percentage': None}
        transcription_data = {
            'used_this_month_seconds': site['seconds'],
            'used_this_month_minutes': site['seconds'] // 60,
            'budget_seconds': None,
            'budget_minutes': None,
            'percentage': None,
            'estimated_cost': round(site['transcription_cost'], 4),
        }

    last_transcription = last_completed_at.isoformat() if last_completed_at else None

    # Build response
    response = {
        'recordings': {
            'total': total,
            'completed': completed,
            'processing': processing,
            'pending': pending,
            'failed': failed
        },
        'storage': {
            'used_bytes': storage_bytes,
            'used_human': format_bytes(storage_bytes)
        },
        'queue': {
            'jobs_queued': jobs_queued,
            'jobs_processing': jobs_processing
        },
        'tokens': tokens_data,
        'transcription': transcription_data,
        'activity': {
            'recordings_today': recordings_today,
            'last_transcription': last_transcription
        }
    }

    # Add user counts for admin scope
    if scope == 'all' and current_user.is_admin:
        total_users = User.query.count()
        # Active = users with recordings in last 30 days
        cutoff = datetime.utcnow() - timedelta(days=30)
        active_users = db.session.query(func.count(func.distinct(Recording.user_id))).filter(
            Recording.created_at >= cutoff
        ).scalar() or 0

        response['users'] = {
            'total': total_users,
            'active': active_users
        }

    return jsonify(response)


# =============================================================================
# Current User
# =============================================================================

@api_v1_bp.route('/tokens/current', methods=['GET'])
@require_scope()
@login_required
def get_current_token():
    """The API token of this request: id, name, scopes and times (mailr spec G1)."""
    from flask import g
    from src.utils.token_auth import current_api_token
    from src.utils.token_auth import is_sso_token
    from src.auth.sso_access_tokens import client_name
    token = current_api_token()
    if token is None:
        return jsonify({'error': translate('server.apiError.no_api_token'), 'code': 'not_found'}), 404

    def _z(dt):
        return dt.isoformat(timespec='microseconds') + 'Z' if dt else None
    if is_sso_token(token):
        return jsonify({
            'id': None,
            'name': token.name,
            'scopes': token.scope_list,
            'created_at': _z(token.created_at),
            'expires_at': _z(token.expires_at),
            'last_used_at': None,
            'via': 'header',
            'sso_client_id': token.client_id,
            'sso_client_name': client_name(token.client_id),
        })
    return jsonify({
        'id': token.id,
        'name': token.name,
        'scopes': token.scope_list,
        'created_at': _z(token.created_at),
        'expires_at': _z(token.expires_at),
        'last_used_at': _z(token.last_used_at),
        'via': 'query' if g.get('api_token_via_query') else 'header',
        'sso_client_id': token.sso_client_id,
        'sso_client_name': client_name(token.sso_client_id),
    })


@api_v1_bp.route('/tokens/current', methods=['DELETE'])
@require_scope()
@login_required
def revoke_current_token():
    """Revoke the API token of this request, and only that one.

    A scoped token cannot reach DELETE /api/tokens/<id> (it has no scope mark),
    so a client that holds only a scoped token revokes it here, for example
    when its user signs out. Revoking deletes the row, as Account settings
    does. An SSO access token or a session has no token row to revoke.
    """
    from src.utils.token_auth import current_api_token, is_sso_token
    token = current_api_token()
    if token is None or is_sso_token(token):
        return jsonify({'error': translate('server.apiError.no_api_token'), 'code': 'no_api_token'}), 400
    current_app.logger.info("API token %s of user %s revoked by itself", token.id, token.user_id)
    from src.services import audit
    audit.record_in_tx('token.revoked', details={'token_id': token.id})
    db.session.delete(token)
    db.session.commit()
    return jsonify({'message': translate('server.apiMessage.tokenRevoked')}), 200


def _sso_account_refusal(f):
    """Answer the exchange with the refusal code of its SSO token.

    A valid SSO token whose subject has no account is refused here with its
    code (403 or 409) instead of the 401 of an invalid token
    (src/auth/sso_access_tokens.py)."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        from src.utils.token_auth import current_api_token, signed_in_by_session
        if not signed_in_by_session() and current_api_token() is None:
            from src.auth.sso_access_tokens import refusal_response
            refused = refusal_response()
            if refused is not None:
                body, status = refused
                return jsonify(body), status
        return f(*args, **kwargs)
    return wrapper


@api_v1_bp.route('/tokens/exchange', methods=['POST'])
@require_scope()
@rate_limit("10 per hour")
@_sso_account_refusal
@login_required
def exchange_sso_token():
    """Trade an SSO access token for a scoped API token.

    Accepted only from a request authenticated by an SSO access token
    (src/auth/sso_access_tokens.py) whose client is in
    SSO_API_EXCHANGE_CLIENTS: an API token or a browser session is refused,
    so a leaked API token cannot mint more of itself. The route is left out
    of the served openapi.json, so a tool server built from the document
    never offers it to a model; it is documented in the API reference. The scopes are
    a subset of the ceiling of the exchanging client (its SSO_API_CLIENT_SCOPES
    entry within SSO_API_SCOPES), and the per-account token cap applies.
    """
    from src.utils.token_auth import current_api_token, is_sso_token
    from src.auth.sso_access_tokens import granted_scopes, exchange_client_for
    from src.api.tokens import issue_token, is_valid_token_expires_in_days
    sso_token = current_api_token()
    if not is_sso_token(sso_token):
        return jsonify({'error': translate('server.apiError.sso_token_required'),
                        'code': 'sso_token_required'}), 403
    # Only the clients in SSO_API_EXCHANGE_CLIENTS may mint a stored token;
    # a tool server such as Open WebUI is allowed per request only.
    client_id = exchange_client_for(sso_token)
    if client_id is None:
        current_app.logger.info("SSO token exchange refused for user %s: client %s may not exchange",
                                sso_token.user_id, sso_token.client_id)
        return jsonify({'error': translate('server.apiError.sso_exchange_not_allowed'),
                        'code': 'sso_exchange_not_allowed'}), 403

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    name = data.get('name')
    if not isinstance(name, str) or not name.strip():
        return jsonify({'error': translate('server.apiError.name_required'), 'code': 'invalid_parameter'}), 400
    name = name.strip()
    if len(name) > 100:
        return jsonify({'error': translate('server.apiError.token_name_too_long', max=100),
                        'code': 'invalid_parameter'}), 400

    expires_in_days = data.get('expires_in_days', 0)
    if not is_valid_token_expires_in_days(expires_in_days):
        return jsonify(api_error('invalid_expires_in_days')), 400

    # The ceiling of the primary exchanging client (SSO_API_CLIENT_SCOPES
    # within SSO_API_SCOPES). An empty ceiling refuses every exchange with 400.
    allowed = granted_scopes(client_id)
    if not allowed:
        current_app.logger.info("SSO token exchange refused for user %s: client %s has no scope",
                                sso_token.user_id, client_id)
        return jsonify({
            'error': translate('server.apiError.sso_scopes_not_allowed', allowed=''),
            'code': 'invalid_parameter',
            'allowed_scopes': [],
        }), 400
    if 'scopes' in data:
        from src.models.api_token import parse_scopes
        scopes_value, error = parse_scopes(data.get('scopes'))
        if error:
            return jsonify({'error': error, 'code': 'invalid_parameter'}), 400
        requested = None if scopes_value is None else frozenset(json.loads(scopes_value))
        if requested is None or not requested <= allowed:
            return jsonify({
                'error': translate('server.apiError.sso_scopes_not_allowed', allowed=', '.join(sorted(allowed))),
                'code': 'invalid_parameter',
                'allowed_scopes': sorted(allowed),
            }), 400
    else:
        requested = allowed
    response, status = issue_token(sso_token.user_id, name, expires_in_days,
                                   json.dumps(sorted(requested)), sso_client_id=client_id)
    if status == 201:
        current_app.logger.info("API token created through SSO token exchange for user %s by client %s",
                                sso_token.user_id, client_id)
    return response, status


# Features this server supports (mailr spec G1). A key appears when the feature
# ships; a missing key means false.
CAPABILITY_FEATURES = {
    'token_scopes': True,
    'token_self_revoke': True,
    'storage_quota': True,
    'changes_feed': True,
    'etags': True,
    'webhook_signature_v2': True,
    'external_refs': True,
    'upload_idempotency': True,
    'share_links': True,
    'chat_sources': True,
}
# search: {'keyword': True, 'semantic': <Inquire on>} is filled in get_capabilities.


def _can_create_groups(user):
    """Whether the user may create groups (#576); imported late to avoid a cycle."""
    from src.api.groups import can_create_groups
    return can_create_groups(user)


@api_v1_bp.route('/capabilities', methods=['GET'])
@require_scope()
@login_required
def get_capabilities():
    """Feature discovery for API clients; read this instead of the version string."""
    from src.config.version import get_version
    features = dict(CAPABILITY_FEATURES)
    from src.utils import system_settings
    features['internal_sharing'] = bool(system_settings.get('enable_internal_sharing'))
    features['attachments'] = bool(system_settings.get('enable_attachments'))
    features['native_auth'] = True
    from src.services.public_shares import public_sharing_enabled, user_can_share_publicly
    features['public_sharing'] = public_sharing_enabled()
    features['can_share_publicly'] = user_can_share_publicly(current_user, features['public_sharing'])
    features['can_create_groups'] = _can_create_groups(current_user)
    from src.services.search_v1 import semantic_available
    features['search'] = {'keyword': True, 'semantic': semantic_available()}
    from src.auth.sso_access_tokens import is_enabled as sso_access_tokens_enabled
    features['sso_token_exchange'] = sso_access_tokens_enabled()
    # Voice identification (#705): the server setting and the permission of
    # the account. The token also needs the voice scope.
    from src.services import voice_identify
    features['voice_identify'] = voice_identify.available_for(current_user)
    features['inquire'] = {
        'enabled': settings_spec.ENABLE_INQUIRE_MODE.read(),
        'agent': os.environ.get('ENABLE_INQUIRE_AGENT', 'false').lower() == 'true',
    }
    features['auto_export'] = os.environ.get('ENABLE_AUTO_EXPORT', 'false').lower() == 'true'
    features['auto_processing'] = os.environ.get('ENABLE_AUTO_PROCESSING', 'false').lower() == 'true'
    return jsonify({
        'speakr_version': get_version(),
        'api_version': '1.1',
        'features': features,
        # True only when the administrator states that the text, chat and
        # embedding endpoints all run on machines they control.
        'models_local': os.environ.get('MODELS_ARE_LOCAL', 'false').lower() == 'true',
    })


@api_v1_bp.route('/sso/status', methods=['GET'])
@public_route
@rate_limit("30 per minute")
def get_sso_status():
    """Whether SSO token exchange is available, for apps that have no token yet.

    No authentication and no token handling: a token sent here is ignored,
    and the per-token limits do not apply. Only a per-IP limit does. Only the
    two values are returned: no version and no client IDs."""
    from src.auth.sso_access_tokens import allowed_clients, exchange_available, exchange_clients
    try:
        exchange = exchange_available()
    except Exception:
        current_app.logger.info("SSO status could not be read", exc_info=True)
        exchange = False
    client_id = request.args.get('client_id')
    allowed = None
    if client_id is not None:
        allowed = bool(exchange and client_id in exchange_clients() and client_id in allowed_clients())
    return jsonify({
        'sso_token_exchange': exchange,
        'exchange_client_allowed': allowed,
    })


@api_v1_bp.route('/users/me', methods=['GET'])
@require_scope('read')
@login_required
def get_current_user():
    """
    Return the authenticated user's profile.

    Companion apps and automation flows need a way to display the current
    user's identity (issue #281). This endpoint returns a stable subset of the
    profile and preferences fields plus the user's group memberships.
    """
    memberships = []
    for membership in (current_user.group_memberships or []):
        if membership.group is None:
            continue
        memberships.append({
            'group_id': membership.group_id,
            'group_name': membership.group.name,
            'role': membership.role,
            'joined_at': membership.joined_at.isoformat() if membership.joined_at else None,
        })

    return jsonify({
        'id': current_user.id,
        'username': current_user.username,
        'email': current_user.email,
        'name': current_user.name,
        'job_title': current_user.job_title,
        'company': current_user.company,
        'is_admin': bool(current_user.is_admin),
        'email_verified': bool(current_user.email_verified),
        'sso_provider': current_user.sso_provider,
        'can_share_publicly': bool(current_user.can_share_publicly),
        # Whether this user may create groups (#576)
        'can_create_groups': _can_create_groups(current_user),
        'preferences': {
            'ui_language': current_user.ui_language,
            'transcription_language': current_user.transcription_language,
            'output_language': current_user.output_language,
            'extract_events': bool(current_user.extract_events),
            'auto_speaker_labelling': bool(current_user.auto_speaker_labelling),
            'auto_speaker_labelling_threshold': current_user.auto_speaker_labelling_threshold,
            # None means enabled, as in processing (#412 audit S10).
            'auto_summarization': current_user.auto_summarization is not False,
            'show_timestamps_simple_view': bool(current_user.show_timestamps_simple_view),
            'editor_autosave': bool(current_user.editor_autosave),
            # None means on (an account from before the setting).
            'keyboard_shortcuts': current_user.keyboard_shortcuts is not False,
            # None means shown, and below the notes.
            'show_speaker_stats': current_user.show_speaker_stats is not False,
            'files_position': 'above' if current_user.files_position == 'above' else 'below',
            'stats_position': 'above' if current_user.stats_position == 'above' else 'below',
            'auto_translation': bool(current_user.auto_translation),
            'notify_email_on_completion': bool(current_user.notify_email_on_completion),
            'summary_prompt': current_user.summary_prompt,
            'title_prompt': current_user.title_prompt,
            'summary_include_notes': bool(current_user.summary_include_notes),
            'summary_include_timestamps': bool(current_user.summary_include_timestamps),
            'transcription_hotwords': current_user.transcription_hotwords,
            'transcription_initial_prompt': current_user.transcription_initial_prompt,
            # The per-user diarize preference has had no control since Aug 2025
            # and was never read; report what transcription actually does.
            'diarize': _effective_diarize(),
        },
        'group_memberships': memberships,
        # Storage used and the quota, NULL when there is none (#413). An upload
        # over the quota is refused with 507 and code storage_quota_exceeded.
        'storage': _storage_usage_for_api(current_user),
    })


def _storage_usage_for_api(user):
    from src.services.storage_quota import usage
    u = usage(user)
    return {'used_bytes': u['used_bytes'], 'quota_bytes': u['quota_bytes'],
            'available_bytes': u['available_bytes']}


# =============================================================================
# Recordings List with Enhanced Filtering
# =============================================================================

def _updated_at_z(recording):
    from src.services.recording_changes import effective_updated_at, iso_z
    return iso_z(effective_updated_at(recording))


def _recording_list_item(r, refs=None, shared=None, member_group_ids=None):
    """One recording as GET /recordings lists it; the changes feed uses the same shape.

    refs: this caller's external references of the recording, when the caller
    loaded them for a whole page (refs_map); otherwise read here.
    member_group_ids: the caller's groups, read once for a page (group_ids_of).
    """
    if refs is None:
        from src.services.external_refs import refs_for
        refs = [x.to_dict() for x in refs_for(r.id, current_user.id)]
    from src.services.recording_changes import effective_updated_at, iso_z
    from src.services.recording_scope import visible_folder
    # A shared row replaces folder and folder_id from its share (#516).
    folder = visible_folder(r, current_user.id) if shared is None else None
    return {
        'id': r.id,
        'title': r.title,
        'status': r.status,
        'created_at': r.created_at.isoformat() if r.created_at else None,
        'completed_at': r.completed_at.isoformat() if r.completed_at else None,
        'meeting_date': r.meeting_date.isoformat() if r.meeting_date else None,
        'file_size': r.file_size,
        'original_filename': r.original_filename,
        'mime_type': r.mime_type,
        'participants': r.participants,
        'is_inbox': r.is_inbox,
        'is_highlighted': r.is_highlighted,
        'is_archived': bool(r.is_archived),
        'audio_available': r.audio_deleted_at is None,
        'audio_duration': r.get_audio_duration(),
        'has_transcription': (bool(r.transcription) if r.list_has_transcription is None
                              else bool(r.list_has_transcription)),
        'has_summary': (bool(r.summary) if r.list_has_summary is None
                        else bool(r.list_has_summary)),
        'has_translation': (bool(r.transcription_translation) if r.list_has_translation is None
                            else bool(r.list_has_translation)),
        'processing_time_seconds': r.processing_time_seconds,
        'transcription_duration_seconds': r.transcription_duration_seconds,
        'summarization_duration_seconds': r.summarization_duration_seconds,
        'translation_duration_seconds': r.translation_duration_seconds,
        'folder_id': folder['id'] if folder else None,
        'folder': folder,
        'deletion_exempt': r.deletion_exempt,
        'error_message': r.error_message if r.status == 'FAILED' else None,
        'tags': [{'id': t.id, 'name': t.name, 'color': t.color} for t in (
            r.get_display_tags(current_user, member_group_ids) if shared is None else ())],
        'keep_audio_only': r.keep_audio_only,
        'updated_at': iso_z(effective_updated_at(r)),
        'external_refs': refs,
        'is_shared': False,
        'owner': None,
        'share': None,
    } if shared is None else dict(_recording_list_item(r, refs, member_group_ids=member_group_ids), **shared)


def _list_etag(response, total):
    """Weak ETag and If-None-Match for a page of GET /recordings (D#662)."""
    from src.services.recording_changes import list_etag_response
    return list_etag_response(response, total)


@api_v1_bp.route('/recordings', methods=['GET'])
@require_scope('read')
@login_required
def list_recordings():
    """
    List recordings with filtering and pagination.

    Query params:
        page: Page number (default: 1)
        per_page: Items per page (default: 25, max: 100)
        status: Filter by status (pending, processing, completed, failed, all);
            pending is PENDING or QUEUED, processing is STITCHING, PROCESSING or SUMMARIZING
        sort_by: Sort field (created_at, meeting_date, title, file_size, status)
        sort_order: asc or desc (default: desc)
        date_from: Filter from date (ISO format, 1800 to 2100; else 400)
        date_to: Filter to date (ISO format, 1800 to 2100; else 400)
        tag_id: Filter by tag ID
        q: Search query (title, participants)
        inbox: Filter by inbox status (true/false)
        starred: Filter by starred status (true/false)
        archived: Filter by archive status (true/false); omitted returns both
        scope: own (default), shared or all
        owner_id: Only recordings of this owner
        updated_since: Only recordings changed after this time (ISO 8601)
        date_field: What date_from and date_to filter: created_at (default)
                    or meeting_date
    """
    # An id or page past the column range names nothing: 400 (#664)
    arg_error = id_args_error(('tag_id', 'folder_id', 'owner_id', 'page', 'per_page'))
    if arg_error:
        return arg_error
    # Parse query parameters
    page = request.args.get('page', 1, type=int)
    per_page = min(request.args.get('per_page', 25, type=int), 100)
    status_filter = request.args.get('status', 'all').lower()
    sort_by = request.args.get('sort_by', 'created_at')
    sort_order = request.args.get('sort_order', 'desc').lower()
    date_from = request.args.get('date_from')
    date_to = request.args.get('date_to')
    tag_id = request.args.get('tag_id', type=int)
    folder_filter = request.args.get('folder_id', '').strip()
    search_query = request.args.get('q', '').strip()
    inbox_filter = request.args.get('inbox')
    starred_filter = request.args.get('starred')
    archived_filter = request.args.get('archived')
    updated_since = request.args.get('updated_since')
    from src.services.recording_scope import SCOPES, join_personal_state, personal_flag, scope_condition
    scope = request.args.get('scope', 'own')
    if scope not in SCOPES:
        return jsonify({'error': translate('server.apiError.invalid_scope'), 'code': 'invalid_parameter'}), 400
    owner_id = request.args.get('owner_id', type=int)
    date_field = request.args.get('date_field', 'created_at')
    if date_field not in ('created_at', 'meeting_date'):
        return jsonify({'error': translate('server.apiError.invalid_date_field'),
                        'code': 'invalid_parameter'}), 400

    # Base query - user's recordings.
    # Eager-load folder and tag-association+Tag so the list builder
    # doesn't trigger one lazy SELECT per row for folder access (25
    # rows -> 25 extra queries) and one per tag association (another
    # ~50 queries on a typical page). This collapses ~75 queries into
    # the single paginated SELECT plus two joined-table joins.
    from src.services.recording_list import api_v1_list_load_options
    query = (
        Recording.query
        .options(*api_v1_list_load_options())
        .filter(scope_condition(current_user.id, scope))
    )
    if scope != 'own':
        query = join_personal_state(query, current_user.id)
    if owner_id is not None:
        query = query.filter(Recording.user_id == owner_id)

    # Status filter
    if status_filter == 'pending':
        query = query.filter(Recording.status.in_(WAITING_STATUSES))
    elif status_filter == 'processing':
        query = query.filter(Recording.status.in_(RUNNING_STATUSES))
    elif status_filter == 'completed':
        query = query.filter(Recording.status == 'COMPLETED')
    elif status_filter == 'failed':
        query = query.filter(Recording.status == 'FAILED')
    # 'all' = no status filter

    # Date filters
    # Aware values are converted to the naive-UTC storage convention; a bare
    # date_to includes that whole day (#412 B8).
    from src.utils.dates import to_utc_naive
    # A value that is not an ISO 8601 date or date-time from 1800 to 2100 is
    # refused, as updated_since is, not dropped (#631).
    date_column = Recording.meeting_date if date_field == 'meeting_date' else Recording.created_at
    bounds = {}
    for field, value in (('date_from', date_from), ('date_to', date_to)):
        if not value:
            continue
        try:
            parsed = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
        except ValueError:
            parsed = None
        if parsed is None or not (FILTER_DATE_MIN <= parsed.date() <= FILTER_DATE_MAX):
            return jsonify({'error': translate('server.apiError.invalid_date_filter', field=field),
                            'code': 'invalid_parameter'}), 400
        bounds[field] = to_utc_naive(parsed)

    if 'date_from' in bounds:
        query = query.filter(date_column >= bounds['date_from'])

    if 'date_to' in bounds:
        if len(date_to.strip()) == 10:
            query = query.filter(date_column < bounds['date_to'] + timedelta(days=1))
        else:
            query = query.filter(date_column <= bounds['date_to'])

    # External references (mailr spec G8): only the caller's own.
    external_system = request.args.get('external_system')
    external_ref = request.args.get('external_ref')
    if external_system or external_ref:
        if not (external_system and external_ref):
            return jsonify({'error': translate('server.apiError.external_ref_pair_required'),
                            'code': 'invalid_parameter'}), 400
        from src.models import RecordingExternalRef
        ref_query = db.session.query(RecordingExternalRef.recording_id).filter(
            RecordingExternalRef.user_id == current_user.id,
            RecordingExternalRef.system == external_system,
            RecordingExternalRef.ref == external_ref)
        if request.args.get('external_kind'):
            ref_query = ref_query.filter(RecordingExternalRef.kind == request.args['external_kind'])
        query = query.filter(Recording.id.in_(ref_query))

    changed_column = db.func.coalesce(Recording.updated_at, Recording.created_at)
    if updated_since:
        try:
            since = to_utc_naive(datetime.fromisoformat(updated_since.replace('Z', '+00:00')))
        except ValueError:
            return jsonify({'error': translate('server.apiError.invalid_updated_since'),
                            'code': 'invalid_parameter'}), 400
        query = query.filter(changed_column > since)

    # Tag filter
    if tag_id:
        # A tag the caller cannot see matches nothing, as on /api/v1/search,
        # so a tag of another user cannot be probed through a shared
        # recording (#851).
        from src.services.library_labels import visible_tag_ids
        if visible_tag_ids(current_user.id, [tag_id]):
            query = query.join(RecordingTag).filter(RecordingTag.tag_id == tag_id)
        else:
            query = query.filter(db.false())

    # Folder filter. Accepts an integer folder id, or the literal "none" to
    # return recordings that are not in any folder. Anything else is a 400,
    # as on /api/v1/search, so a bad value never returns the unfiltered list (#514).
    if folder_filter:
        if folder_filter.lower() == 'none':
            # Recordings with no folder the caller sees
            from src.services.recording_access import no_visible_folder_condition
            query = query.filter(no_visible_folder_condition(current_user))
        elif folder_filter.isdecimal():
            folder_id = int(folder_filter)
            # include_children=true adds the folder's descendants (#585).
            if request.args.get('include_children', '').lower() == 'true':
                from src.services.folder_tree import folder_filter_ids
                query = query.filter(Recording.folder_id.in_(folder_filter_ids(folder_id)))
            else:
                query = query.filter(Recording.folder_id == folder_id)
            # Only through a folder the caller sees on the recording (#851).
            from src.services.recording_access import visible_folder_condition
            query = query.filter(visible_folder_condition(current_user))
        else:
            return jsonify({'error': translate('server.apiError.invalid_folder_id'),
                            'code': 'invalid_parameter'}), 400

    # Search filter
    if search_query:
        # text_contains: letters outside ASCII in any case on SQLite too (#837)
        from src.utils.search import text_contains
        query = query.filter(
            or_(
                text_contains(Recording.title, search_query),
                text_contains(Recording.participants, search_query)
            )
        )

    # Inbox and starred filters: the caller's own value (a recipient's is on
    # SharedRecordingState).
    if inbox_filter is not None:
        is_inbox = inbox_filter.lower() == 'true'
        query = query.filter((personal_flag(current_user.id, 'is_inbox', True) if scope != 'own'
                              else Recording.is_inbox) == is_inbox)

    if starred_filter is not None:
        is_starred = starred_filter.lower() == 'true'
        query = query.filter((personal_flag(current_user.id, 'is_highlighted', False) if scope != 'own'
                              else Recording.is_highlighted) == is_starred)

    # Archive filter (#394). The API keeps returning archived recordings by
    # default so existing integrations see no change.
    if archived_filter is not None:
        is_archived = archived_filter.lower() == 'true'
        query = query.filter((personal_flag(current_user.id, 'is_archived', False) if scope != 'own'
                              else db.func.coalesce(Recording.is_archived, False)) == is_archived)

    # Sorting
    sort_columns = {
        'created_at': Recording.created_at,
        'meeting_date': Recording.meeting_date,
        'title': Recording.title,
        'file_size': Recording.file_size,
        'status': Recording.status,
        'updated_at': changed_column,
    }
    sort_column = sort_columns.get(sort_by, Recording.created_at)

    if sort_order == 'asc':
        query = query.order_by(sort_column.asc())
    else:
        query = query.order_by(sort_column.desc())

    # Pagination
    pagination = query.paginate(page=page, per_page=per_page, error_out=False)

    # Build response
    from src.services.external_refs import refs_map
    from src.services.recording_scope import share_details
    page_refs = refs_map([r.id for r in pagination.items], current_user.id)
    from src.services.recording_list import group_ids_of
    page_shared = share_details(pagination.items, current_user)
    member_group_ids = group_ids_of(current_user, pagination.items)
    recordings = [_recording_list_item(r, page_refs.get(r.id, []), page_shared.get(r.id), member_group_ids)
                  for r in pagination.items]

    response = jsonify({
        'recordings': recordings,
        'pagination': {
            'page': pagination.page,
            'per_page': pagination.per_page,
            'total': pagination.total,
            'total_pages': pagination.pages,
            'has_next': pagination.has_next,
            'has_prev': pagination.has_prev
        }
    })
    return _list_etag(response, pagination.total)


# =============================================================================
# Recording Detail
# =============================================================================

def _conditional(prefix):
    """Weak ETag and If-None-Match for a GET on one recording (mailr spec G11).

    The tag holds the recording id, its updated_at and a hash of the body, so
    it also changes when something outside the recording changes the answer
    (a tag or folder name, the viewer's transcript template, voice
    suggestions). It runs after the view, so the view's access check comes
    first and a caller without access gets 403 or 404, never 304.
    """
    def decorator(view):
        @wraps(view)
        def wrapper(recording_id, *args, **kwargs):
            from flask import make_response
            from src.services.recording_changes import detail_etag_response
            response = make_response(view(recording_id, *args, **kwargs))
            if response.status_code != 200 or response.direct_passthrough:
                return response
            recording = db.session.get(Recording, recording_id)
            return detail_etag_response(response, prefix, recording_id, recording)
        return wrapper
    return decorator


@api_v1_bp.route('/search', methods=['GET'])
@require_scope('read')
@rate_limit(os.environ.get('API_SEARCH_RATE_LIMIT', '30 per minute'), key_func=token_rate_key)
@login_required
def search_recordings_v1():
    """Search titles, participants, notes, summaries and transcripts (mailr spec G3).

    Query params: q (2 to 500 characters), mode (keyword | semantic | auto),
    fields, scope (own), recording_ids, tag_id, folder_id, include_children, speaker,
    date_from, date_to, date_field (meeting_date | created_at), limit (1-50),
    page (keyword mode).
    """
    from src.services import search_v1
    # An id or page past the column range names nothing: 400 (#664)
    arg_error = id_args_error(('tag_id', 'folder_id', 'recording_ids', 'page', 'limit'))
    if arg_error:
        return arg_error
    args = request.args
    q = (args.get('q') or '').strip()
    if not 2 <= len(q) <= 500:
        return jsonify({'error': translate('server.apiError.invalid_query_length'), 'code': 'invalid_parameter'}), 400
    mode = args.get('mode', 'keyword')
    if mode not in ('keyword', 'semantic', 'auto'):
        return jsonify({'error': translate('server.apiError.invalid_search_mode'), 'code': 'invalid_parameter'}), 400
    scope = args.get('scope', 'own')
    if scope not in ('own', 'shared', 'all'):
        return jsonify({'error': translate('server.apiError.invalid_scope'), 'code': 'invalid_parameter'}), 400
    fields = tuple(f.strip() for f in args.get('fields', ','.join(search_v1.FIELDS)).split(',') if f.strip())
    unknown = [f for f in fields if f not in search_v1.FIELDS]
    if unknown or not fields:
        message = (translate('server.apiError.unknown_fields', fields=', '.join(unknown)) if unknown
                   else translate('server.apiError.no_fields_given'))
        return jsonify({'error': message, 'code': 'invalid_parameter'}), 400
    date_field = args.get('date_field', 'meeting_date')
    if date_field not in ('meeting_date', 'created_at'):
        return jsonify({'error': translate('server.apiError.invalid_date_field'), 'code': 'invalid_parameter'}), 400
    limit = args.get('limit', 20, type=int)
    page = args.get('page', 1, type=int)
    if limit is None or not 1 <= limit <= 50 or page is None or page < 1:
        return jsonify({'error': translate('server.apiError.invalid_search_paging'), 'code': 'invalid_parameter'}), 400
    try:
        recording_ids = [int(x) for x in args.get('recording_ids', '').split(',') if x.strip()] or None
    except ValueError:
        return jsonify({'error': translate('server.apiError.invalid_recording_ids_csv'), 'code': 'invalid_parameter'}), 400
    folder = args.get('folder_id', '').strip()
    folder_id = None
    if folder:
        if folder.lower() == 'none':
            folder_id = 'none'
        elif folder.isdecimal():
            folder_id = int(folder)
        else:
            return jsonify({'error': translate('server.apiError.invalid_folder_id'), 'code': 'invalid_parameter'}), 400
    filters = dict(recording_ids=recording_ids, tag_id=args.get('tag_id', type=int), folder_id=folder_id,
                   include_children=args.get('include_children', '').lower() == 'true',
                   date_from=args.get('date_from') or None, date_to=args.get('date_to') or None,
                   date_field=date_field, scope=scope)
    speaker = (args.get('speaker') or '').strip() or None
    # A diarization label (SPEAKER_00) names nobody: the filter is ignored.
    if speaker and is_generic_speaker_label(speaker):
        speaker = None

    use_semantic = mode == 'semantic' or (mode == 'auto' and search_v1.semantic_available())
    if mode == 'semantic' and not search_v1.semantic_available():
        return jsonify({'error': translate('server.apiError.semantic_search_unavailable'),
                        'code': 'semantic_unavailable'}), 409
    try:
        if use_semantic:
            # The dates are checked the same way in both modes.
            search_v1.candidate_query(current_user, ['x'], ('title',), **filters)
            results = search_v1.semantic_search(current_user, q, limit=limit, speaker=speaker, **filters)
            has_more = False
        else:
            results, has_more = search_v1.keyword_search(current_user, q, fields=fields, speaker=speaker,
                                                         limit=limit, page=page, **filters)
    except search_v1.SearchError as e:
        return jsonify({'error': str(e), 'code': e.code}), e.status
    body = {'query': q, 'mode_used': 'semantic' if use_semantic else 'keyword',
            'results': results, 'page': page if not use_semantic else 1, 'has_more': has_more}
    if use_semantic:
        # The embeddings were unavailable and a keyword search was run instead (#723).
        from src.services.embeddings import SEARCH_MODE_KEYWORD, search_mode_of
        search_mode, reason = search_mode_of(results)
        if search_mode == SEARCH_MODE_KEYWORD:
            body['mode_used'] = 'keyword'
            body['degraded_reason'] = reason
    return jsonify(body)


def _ref_recording(recording_id, require_edit):
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return None, (jsonify({'error': translate('server.apiError.recording_not_found'), 'code': 'not_found'}), 404)
    if not has_recording_access(recording, current_user, require_edit=require_edit):
        return None, (jsonify(api_error('permission_denied')), 403)
    return recording, None


@api_v1_bp.route('/recordings/<int:recording_id>/external-refs', methods=['GET'])
@require_scope('read')
@login_required
def list_external_refs(recording_id):
    """Your external references on a recording (mailr spec G8)."""
    from src.services.external_refs import refs_for
    recording, err = _ref_recording(recording_id, require_edit=False)
    if err:
        return err
    return jsonify({'external_refs': [r.to_dict() for r in refs_for(recording.id, current_user.id)]})


@api_v1_bp.route('/recordings/<int:recording_id>/external-refs', methods=['POST'])
@require_scope('write')
@login_required
def add_external_ref(recording_id):
    """Add one reference; an existing (system, kind, ref) answers 200 with it."""
    from src.services import external_refs as xr
    recording, err = _ref_recording(recording_id, require_edit=True)
    if err:
        return err
    try:
        row, created = xr.add(recording, current_user.id, xr.validate(request.get_json(silent=True)))
    except xr.RefError as e:
        return jsonify({'error': str(e), 'code': e.code}), e.status
    db.session.commit()
    return jsonify(row.to_dict()), 201 if created else 200


@api_v1_bp.route('/recordings/<int:recording_id>/external-refs', methods=['PUT'])
@require_scope('write')
@login_required
def replace_external_refs(recording_id):
    """Replace your references of one system (?system=) with the given list."""
    from src.services import external_refs as xr
    recording, err = _ref_recording(recording_id, require_edit=True)
    if err:
        return err
    system = request.args.get('system', '')
    body, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    try:
        if not xr._SLUG.match(system):
            raise xr.RefError('external_ref_system_required')
        xr.replace_system(recording, current_user.id, system, xr.validate_list(body.get('external_refs')))
    except xr.RefError as e:
        db.session.rollback()
        return jsonify({'error': str(e), 'code': e.code}), e.status
    db.session.commit()
    return jsonify({'external_refs': [r.to_dict() for r in xr.refs_for(recording.id, current_user.id)]})


@api_v1_bp.route('/recordings/<int:recording_id>/external-refs/<int:ref_id>', methods=['DELETE'])
@require_scope('write')
@login_required
def delete_external_ref(recording_id, ref_id):
    from src.models import RecordingExternalRef
    recording, err = _ref_recording(recording_id, require_edit=True)
    if err:
        return err
    row = db.session.get(RecordingExternalRef, ref_id)
    if row is None or row.recording_id != recording.id or row.user_id != current_user.id:
        return jsonify({'error': translate('server.apiError.reference_not_found'), 'code': 'not_found'}), 404
    db.session.delete(row)
    db.session.commit()
    return '', 204


@api_v1_bp.route('/recordings/<int:recording_id>/share', methods=['POST'])
@require_scope('share')
@login_required
@audit.emits('share.public.created')
def create_public_share(recording_id):
    """Create or reuse a public link (mailr spec G10). Notes are not shared
    unless asked, and a reused link's flags change only with update_existing."""
    from src.services.public_shares import (get_or_create, link_is_https, public_attachments_enabled,
                                            public_sharing_enabled, public_url, share_dict)
    if not public_sharing_enabled():
        return jsonify({'error': translate('server.apiError.public_sharing_off'), 'code': 'feature_disabled'}), 403
    if not getattr(current_user, 'can_share_publicly', True):
        return jsonify({'error': translate('server.apiError.public_link_not_permitted'), 'code': 'not_permitted'}), 403
    if not link_is_https():
        return jsonify({'error': translate('server.apiError.public_link_https_required'), 'code': 'https_required'}), 403
    # Public links are the owner's: 404 for a recording the caller cannot
    # see, 403 for one shared with the caller (recording_access)
    recording, refused = recording_access.find(recording_id, current_user, recording_access.OWN)
    if refused == recording_access.NOT_FOUND:
        return jsonify({'error': translate('server.apiError.recording_not_found'), 'code': 'not_found'}), 404
    if refused:
        return jsonify(api_error('permission_denied')), 403
    data, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    flags = {}
    for key, default in (('share_summary', True), ('share_notes', False), ('share_attachments', False),
                         ('force_new', False), ('update_existing', False)):
        value = data.get(key, default)
        if not isinstance(value, bool):
            return jsonify({'error': translate('server.apiError.invalid_boolean_flag', key=key),
                            'code': 'invalid_parameter'}), 400
        flags[key] = value
    if flags['share_attachments'] and not public_attachments_enabled():
        return jsonify(api_error('public_attachments_disabled')), 403
    days = data.get('expires_in_days')
    if days is not None and (not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 3650):
        return jsonify({'error': translate('server.apiError.invalid_expires_in_days_range'), 'code': 'invalid_parameter'}), 400
    share, created, differ = get_or_create(recording, current_user, flags['share_summary'], flags['share_notes'],
                                           force_new=flags['force_new'], update_existing=flags['update_existing'],
                                           expires_in_days=days, share_attachments=flags['share_attachments'])
    return jsonify({
        'share_url': public_url(share.public_id),
        'existing': not created,
        'flags_differ': differ,
        'share': share_dict(share),
    }), 201 if created else 200


@api_v1_bp.route('/recordings/<int:recording_id>/shares', methods=['GET'])
@require_scope('share')
@login_required
def list_public_shares(recording_id):
    """Your public links of a recording."""
    from src.models import Share
    from src.services.public_shares import public_url, share_dict
    # Public links are the owner's: 404 for a recording the caller cannot
    # see, 403 for one shared with the caller (recording_access)
    recording, refused = recording_access.find(recording_id, current_user, recording_access.OWN)
    if refused == recording_access.NOT_FOUND:
        return jsonify({'error': translate('server.apiError.recording_not_found'), 'code': 'not_found'}), 404
    if refused:
        return jsonify(api_error('permission_denied')), 403
    shares = (Share.query.filter_by(recording_id=recording.id, user_id=current_user.id)
              .order_by(Share.created_at.desc()).all())
    return jsonify({'shares': [dict(share_dict(s), share_url=public_url(s.public_id)) for s in shares]})


@api_v1_bp.route('/shares/<int:share_id>', methods=['DELETE'])
@require_scope('share')
@login_required
def revoke_public_share(share_id):
    from src.models import Share
    from src.services.public_shares import revoke
    share = db.session.get(Share, share_id)
    if share is None or share.user_id != current_user.id:
        return jsonify({'error': translate('server.apiError.share_not_found'), 'code': 'not_found'}), 404
    revoke(share)
    return '', 204


@api_v1_bp.route('/recordings/changes', methods=['GET'])
@require_scope('read')
@login_required
def list_recording_changes():
    """Changes to the user's recordings since a cursor (mailr spec G2).

    Query params:
        cursor: from a previous answer; absent starts a full pass (every live
                recording, no tombstones)
        limit: 1 to 500 (default 100)
        scope: own (default; shared and all arrive with G4)
    """
    from src.services.recording_changes import (CursorError, cursor_expired, decode_cursor,
                                                iso_z, read_changes)
    cursor = request.args.get('cursor') or None
    arg_error = id_args_error(('limit',))
    if arg_error:
        return arg_error
    limit = request.args.get('limit', 100, type=int)
    if limit is None or not 1 <= limit <= 500:
        return jsonify({'error': translate('server.apiError.invalid_limit'), 'code': 'invalid_parameter'}), 400
    scope = request.args.get('scope', 'own')
    if scope not in ('own', 'shared', 'all'):
        return jsonify({'error': translate('server.apiError.invalid_scope'), 'code': 'invalid_parameter'}), 400
    if cursor:
        try:
            changed_at, _, _, full_since = decode_cursor(cursor)
        except CursorError:
            return jsonify({'error': translate('server.apiError.invalid_cursor'), 'code': 'invalid_parameter'}), 400
        if cursor_expired(current_user.id, changed_at, full_since):
            return jsonify({'error': translate('server.apiError.cursor_expired'),
                            'code': 'cursor_expired'}), 410
    items, next_cursor, has_more = read_changes(current_user.id, cursor=cursor, limit=limit, scope=scope)
    from src.services.external_refs import refs_map
    from src.services.recording_scope import share_details
    upserts = [obj for kind, obj in items if kind == 'upsert']
    page_refs = refs_map([obj.id for obj in upserts], current_user.id)
    from src.services.recording_list import group_ids_of
    page_shared = share_details(upserts, current_user)
    member_group_ids = group_ids_of(current_user, upserts)
    changes = []
    for kind, obj in items:
        if kind == 'upsert':
            changes.append({'type': 'upsert', 'recording': _recording_list_item(
                obj, page_refs.get(obj.id, []), page_shared.get(obj.id), member_group_ids)})
        else:
            changes.append({'type': 'delete', 'id': obj.recording_id,
                            'deleted_at': iso_z(obj.deleted_at), 'reason': obj.reason})
    return jsonify({'changes': changes, 'next_cursor': next_cursor, 'has_more': has_more})


@api_v1_bp.route('/recordings/<int:recording_id>', methods=['GET'])
@require_scope('read')
@login_required
@audit.access('recording.viewed', dedup=audit.DEDUP_VIEW)
@_conditional('r')
def get_recording(recording_id):
    """
    Get full recording details.

    Query params:
        include: Comma-separated fields to include (transcription, summary, notes,
                 translation). Default: transcription,summary,notes. The translation
                 text can be as large as the transcription, so it is returned only
                 when translation is named.
        format: 'full' (default) or 'minimal' (excludes large text fields)
    """
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    from src.services.recording_changes import effective_updated_at, iso_z
    from src.services.recording_scope import visible_folder
    include = request.args.get('include', 'transcription,summary,notes')
    include_fields = [f.strip() for f in include.split(',')]
    format_type = request.args.get('format', 'full')

    share = recording_access.share_of(recording, current_user)
    folder = visible_folder(recording, current_user.id, share)
    caller_inbox, caller_highlighted = get_user_recording_status(recording, current_user)

    response = {
        'id': recording.id,
        'title': recording.title,
        'status': recording.status,
        'participants': recording.participants,
        'created_at': recording.created_at.isoformat() if recording.created_at else None,
        'meeting_date': recording.meeting_date.isoformat() if recording.meeting_date else None,
        'completed_at': recording.completed_at.isoformat() if recording.completed_at else None,
        'file_size': recording.file_size,
        'original_filename': recording.original_filename,
        'mime_type': recording.mime_type,
        'is_inbox': caller_inbox,
        'is_highlighted': caller_highlighted,
        'is_archived': get_user_archived(recording, current_user),
        'audio_available': recording.audio_deleted_at is None,
        'audio_duration': recording.get_audio_duration(),
        'processing_time_seconds': recording.processing_time_seconds,
        'transcription_duration_seconds': recording.transcription_duration_seconds,
        'summarization_duration_seconds': recording.summarization_duration_seconds,
        'translation_duration_seconds': recording.translation_duration_seconds,
        'transcription_translation_language': (
            recording.transcription_translation_language if recording.transcription_translation else None),
        'folder_id': folder['id'] if folder else None,
        'folder': folder,
        'deletion_exempt': recording.deletion_exempt,
        'events': [e.api_dict() for e in recording.events] if hasattr(recording, 'events') else [],
        'error_message': recording.error_message if recording.status == 'FAILED' else None,
        # The tags the caller sees, as in the list; never another user's personal ones
        'tags': [{'id': t.id, 'name': t.name, 'color': t.color} for t in recording.get_display_tags(current_user)],
        # The owner's other recordings are not the recipient's to know
        'duplicate_info': recording.get_duplicate_info() if is_owner(recording, current_user) else None,
        'keep_audio_only': recording.keep_audio_only,
        'updated_at': iso_z(effective_updated_at(recording)),
        'external_refs': [x.to_dict() for x in __import__('src.services.external_refs', fromlist=['refs_for'])
                          .refs_for(recording.id, current_user.id)],
    }

    # Include large text fields based on params
    if format_type != 'minimal':
        if 'transcription' in include_fields:
            # Format transcription using user's default template
            response['transcription'] = format_transcription_with_template(
                recording.transcription, current_user
            ) if recording.transcription else None
        if 'summary' in include_fields:
            response['summary'] = recording.summary
        if 'notes' in include_fields:
            response['notes'] = recording.get_user_notes(current_user)
        if 'translation' in include_fields:
            # Same shape as transcription: the user's default template.
            response['transcription_translation'] = format_transcription_with_template(
                recording.transcription_translation, current_user
            ) if recording.transcription_translation else None

    return jsonify(response)


# =============================================================================
# Recording Transcript/Summary/Notes Individual Endpoints
# =============================================================================

@api_v1_bp.route('/recordings/<int:recording_id>/transcript', methods=['GET'])
@require_scope('read')
@login_required
@audit.access('recording.content.read', dedup=audit.DEDUP_VIEW, details={'part': 'transcript'})
@_conditional('t')
def get_transcript(recording_id):
    """
    Get transcript in various formats.

    Query params:
        format: json (default), text, srt, vtt
        translation: true/1/yes renders the stored translation instead
        template_id: format=text only, one of the user's transcript templates
    """
    arg_error = id_args_error(('template_id',))
    if arg_error:
        return arg_error
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    if not recording.transcription:
        return jsonify(api_error('no_transcription')), 404

    format_type = request.args.get('format', 'json').lower()

    use_translation = request.args.get('translation', '').lower() in ('1', 'true', 'yes')
    source = recording.transcription
    extra = {}
    if use_translation:
        if not recording.transcription_translation:
            return jsonify(api_error('no_translation')), 404
        source = recording.transcription_translation
        extra = {'translation': True, 'translation_language': recording.transcription_translation_language}

    if format_type == 'json':
        # One documented shape whatever key set the transcript was stored
        # with (mailr spec G12); optional window: start, end, max_segments.
        from src.services.transcript_segments import canonical_segments, window
        segments = canonical_segments(recording, source)
        if segments is None:
            return jsonify({'format': 'json', 'kind': 'plain', 'segments': [], 'raw': source, **extra})
        try:
            start = request.args.get('start', type=float)
            end = request.args.get('end', type=float)
            max_segments = request.args.get('max_segments', type=int)
        except ValueError:
            start = end = max_segments = None
        if max_segments is not None and max_segments < 1:
            return jsonify({'error': translate('server.apiError.invalid_max_segments'), 'code': 'invalid_parameter'}), 400
        body = {'format': 'json', 'kind': 'segments', 'duration': recording.get_audio_duration(), **extra}
        if start is not None or end is not None or max_segments is not None:
            segments, next_start = window(segments, start, end, max_segments)
            if next_start is not None:
                body['next_start'] = next_start
        body['segments'] = segments
        return jsonify(body)

    elif format_type == 'text':
        # The user's default template, or the one in template_id
        template = None
        if request.args.get('template_id'):
            template_id = request.args.get('template_id', type=int)
            if template_id is not None:
                template = TranscriptTemplate.query.filter_by(id=template_id, user_id=current_user.id).first()
            if template is None:
                return jsonify(api_error('template_not_found')), 404
        formatted = format_transcription_with_template(source, current_user, template)
        return jsonify({
            'format': 'text',
            'content': formatted,
            **extra
        })

    elif format_type in ['srt', 'vtt']:
        from src.utils.transcript_render import subtitle_cue_text, subtitle_voice
        try:
            segments = json.loads(source)
            lines = []

            if format_type == 'vtt':
                lines.append('WEBVTT')
                lines.append('')

            for i, seg in enumerate(segments, 1):
                start = seg.get('start_time', seg.get('start', 0))
                end = seg.get('end_time', seg.get('end', start + 1))
                text = seg.get('sentence') or seg.get('text', '')
                speaker = seg.get('speaker', '')

                # Format timestamps
                def fmt_time(seconds, use_comma=False):
                    h = int(seconds // 3600)
                    m = int((seconds % 3600) // 60)
                    s = int(seconds % 60)
                    ms = int((seconds - int(seconds)) * 1000)
                    sep = ',' if use_comma else '.'
                    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"

                if format_type == 'srt':
                    lines.append(str(i))
                    lines.append(f"{fmt_time(start, True)} --> {fmt_time(end, True)}")
                else:
                    lines.append(f"{fmt_time(start)} --> {fmt_time(end)}")

                # One cue per segment, whatever the text holds (#750)
                text = subtitle_cue_text(text, format_type)
                if speaker:
                    lines.append(f"<v {subtitle_voice(speaker, format_type)}>{text}")
                else:
                    lines.append(text)
                lines.append('')

            return jsonify({
                'format': format_type,
                'content': '\n'.join(lines),
                **extra
            })
        except (json.JSONDecodeError, TypeError):
            return jsonify(api_error('subtitle_generation_failed')), 400

    return jsonify(api_error('unknown_format', format=format_type)), 400


@api_v1_bp.route('/recordings/<int:recording_id>/summary', methods=['GET'])
@require_scope('read')
@login_required
@audit.access('recording.content.read', dedup=audit.DEDUP_VIEW, details={'part': 'summary'})
@_conditional('s')
def get_summary(recording_id):
    """Get summary markdown."""
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    return jsonify({
        'summary': recording.summary,
        'has_summary': bool(recording.summary)
    })


@api_v1_bp.route('/recordings/<int:recording_id>/notes', methods=['GET'])
@require_scope('read')
@login_required
@audit.access('recording.content.read', dedup=audit.DEDUP_VIEW, details={'part': 'notes'})
@_conditional('n')
def get_notes(recording_id):
    """Get notes markdown."""
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    # The owner's notes for the owner; a recipient's own personal notes otherwise.
    notes = recording.get_user_notes(current_user)
    return jsonify({
        'notes': notes,
        'has_notes': bool(notes)
    })


# =============================================================================
# Recording Update Operations
# =============================================================================

# The per-user values of a recording. Each user has their own (the owner's
# on the recording, a recipient's on their SharedRecordingState row), so a
# recipient with view access sets their own, as in the web app and the v1
# notes PUT. The single and the batch PATCH read this one definition.
PER_USER_FLAGS = ('is_inbox', 'is_highlighted', 'is_archived')
PER_USER_FIELDS = PER_USER_FLAGS + ('notes',)


def needs_edit_access(keys, view_keys=()):
    """Whether a PATCH naming keys needs edit access to the recording.

    The per-user fields need view access only, and so do view_keys (the
    batch PATCH's tag changes, which follow the rules of the single add and
    remove); any other key needs edit access.
    """
    return any(key not in PER_USER_FIELDS and key not in view_keys for key in keys)


@api_v1_bp.route('/recordings/<int:recording_id>', methods=['PATCH'])
@require_scope('write')
@login_required
@audit.emits('recording.edited')
def update_recording(recording_id):
    """
    Update recording metadata, notes, or summary.

    Request body (all fields optional):
    {
        "title": "Updated Title",
        "participants": "Alice, Bob",
        "notes": "Updated notes...",
        "summary": "Updated summary...",
        "meeting_date": "2024-01-15T09:00:00Z",
        "is_inbox": false,
        "is_highlighted": true,
        "folder_id": 5            // or null to remove the recording from its folder
    }
    """
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    data, body_error = json_body()
    if body_error:
        return body_error
    if not data:
        return jsonify(api_error('no_data_provided')), 400
    if not isinstance(data, dict):
        return jsonify(api_error('body_must_be_object')), 400

    # The per-user fields need view access only; any other field needs edit
    # access (needs_edit_access, the rule of the batch PATCH too)
    if needs_edit_access(data) and not has_recording_access(recording, current_user, require_edit=True):
        return jsonify(api_error('permission_denied')), 403

    # `keep_audio_only` is set at upload time and dictates whether the
    # processing pipeline retained the video stream. Allowing PATCH to
    # mutate it after the fact would create a misleading record (the
    # file was already processed one way or the other). Reject explicitly
    # rather than silently dropping so misuse surfaces in client logs.
    if 'keep_audio_only' in data:
        return jsonify({
            **api_error('keep_audio_only_immutable')
        }), 400

    # Wrong types and over-long values are refused before any change (#624)
    error = metadata_error(data, {'title': recording.title, 'participants': recording.participants,
                                  'notes': recording.get_user_notes(current_user),
                                  'summary': recording.summary})
    if error:
        return jsonify(error), 400
    # An id, or null to leave the folder; a list or a string is not one,
    # and an id past the column range names no folder (#664, #677)
    if data.get('folder_id') is not None and not is_db_id(data['folder_id']):
        return jsonify(api_error('invalid_folder_id')), 400
    # true/false, "true"/"false" or 0/1; anything else is refused before
    # the first change, never cast with bool() (#665, #674)
    flags, flag_error = flag_fields(data, PER_USER_FLAGS)
    if flag_error:
        return flag_error
    # The date is read as on every path (src/utils/dates.py), and a value
    # that is not one is refused before the first change
    meeting_date = None
    if 'meeting_date' in data:
        try:
            meeting_date = parse_meeting_date(data['meeting_date'])
        except MeetingDateError:
            return jsonify(api_error('invalid_meeting_date')), 400

    # Update fields if provided
    if 'title' in data:
        if data['title'] != recording.title:
            recording.title_source = 'user'
        recording.title = data['title']
    if 'participants' in data:
        recording.participants = clean_participants(data['participants'])
    if 'notes' in data:
        from src.services.recording_state import set_user_notes
        set_user_notes(recording, current_user, data['notes'])
    if 'summary' in data:
        recording.summary = data['summary']
        # An edited summary keeps its prompt; an emptied one has none.
        if not (data['summary'] or '').strip():
            recording.clear_summary_prompt_used()
    if 'meeting_date' in data:
        recording.meeting_date = meeting_date
    if 'is_inbox' in flags or 'is_highlighted' in flags:
        # Inbox and star are per user: a shared editor sets their own (#599)
        set_user_recording_status(
            recording, current_user,
            is_inbox=flags.get('is_inbox'),
            is_highlighted=flags.get('is_highlighted'),
            commit=False)
    if 'is_archived' in flags:
        # Per user, like the web app: a shared editor archives it for
        # themselves only (#394).
        set_user_archived(recording, current_user, flags['is_archived'], commit=False)
    if 'folder_id' in data:
        from src.services.folder_assign import (assign_folder, folder_assign_error,
                                                folders_disabled_refusal, share_refusal)
        # A move into a folder needs folders on, as on the web; taking the
        # recording out of its folder does not
        new_folder_id = data['folder_id']
        target = None
        if new_folder_id is not None:
            refusal = folders_disabled_refusal()
            if refusal is not None:
                db.session.rollback()
                return refusal
            from src.models.organization import Folder
            target = db.session.get(Folder, new_folder_id)
            if not target:
                return jsonify(api_error('folder_id_not_found', folderId=new_folder_id)), 404
        error_key = folder_assign_error(recording, target, current_user, 'target_folder_access_denied')
        if error_key:
            db.session.rollback()
            return jsonify(api_error(error_key)), 403
        # A move that shares the recording needs the share scope on a scoped
        # token, as tagging does, and one that ends its protection the delete
        # scope; a refusal leaves every field as it was.
        from src.services.retention import DeleteScopeWatch
        watch = DeleteScopeWatch()
        watch.note(recording)
        refusal = share_refusal(assign_folder(
            recording, target, by_owner=is_owner(recording, current_user))) or watch.refusal()
        if refusal is not None:
            db.session.rollback()
            return refusal

    # The notes of a recipient are personal notes, not an edit of the recording.
    audit.edited(recording, [f for f in ('title', 'participants', 'summary', 'meeting_date') if f in data]
                 + (['notes'] if 'notes' in data and is_owner(recording, current_user) else []))
    db.session.commit()

    # recording.updated goes out from the change listener after the commit
    # (src/services/recording_changes.py), the same for every write path.

    from src.services.recording_scope import visible_folder
    folder = visible_folder(recording, current_user.id, recording_access.share_of(recording, current_user))
    caller_inbox, caller_highlighted = get_user_recording_status(recording, current_user)
    return jsonify({
        'success': True,
        'recording': {
            'id': recording.id,
            'title': recording.title,
            'participants': recording.participants,
            'notes': recording.get_user_notes(current_user),
            'summary': recording.summary,
            'meeting_date': recording.meeting_date.isoformat() if recording.meeting_date else None,
            'is_inbox': caller_inbox,
            'is_highlighted': caller_highlighted,
            'is_archived': get_user_archived(recording, current_user),
            # The folder the caller sees, as on the detail route
            'folder_id': folder['id'] if folder else None,
            'updated_at': _updated_at_z(recording),
        }
    })


@api_v1_bp.route('/recordings/<int:recording_id>/notes', methods=['PUT'])
@require_scope('write')
@login_required
@audit.emits('recording.edited')
def replace_notes(recording_id):
    """Replace notes entirely."""
    recording = db.session.get(Recording, recording_id)
    # Notes are per user, as in the web app: a recipient with view access
    # writes their personal notes, never the owner's.
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    data, body_error = json_object_body()
    if body_error:
        return body_error
    if 'notes' not in data:
        return jsonify(api_error('notes_field_required')), 400
    error = metadata_error({'notes': data['notes']}, {'notes': recording.get_user_notes(current_user)})
    if error:
        return jsonify(error), 400

    from src.services.recording_state import set_user_notes
    set_user_notes(recording, current_user, data['notes'])
    if is_owner(recording, current_user):
        audit.edited(recording, ['notes'])
    db.session.commit()

    return jsonify({'success': True, 'notes': recording.get_user_notes(current_user)})


@api_v1_bp.route('/recordings/<int:recording_id>/summary', methods=['PUT'])
@require_scope('write')
@login_required
@audit.emits('recording.edited')
def replace_summary(recording_id):
    """Replace summary entirely."""
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    if not has_recording_access(recording, current_user, require_edit=True):
        return jsonify(api_error('permission_denied')), 403

    data, body_error = json_object_body()
    if body_error:
        return body_error
    if 'summary' not in data:
        return jsonify(api_error('summary_field_required')), 400
    error = metadata_error({'summary': data['summary']}, {'summary': recording.summary})
    if error:
        return jsonify(error), 400

    recording.summary = data['summary']
    # Text from outside replaces the summary: no stored prompt produced it.
    recording.clear_summary_prompt_used()
    audit.edited(recording, ['summary'])
    db.session.commit()

    return jsonify({'success': True, 'summary': recording.summary})


# =============================================================================
# Recording Delete
# =============================================================================

@api_v1_bp.route('/recordings/<int:recording_id>', methods=['DELETE'])
@require_scope('delete')
@login_required
@audit.emits('recording.deleted')
def delete_recording(recording_id):
    """Delete a recording: the owner's own, or any recording for an admin."""
    from src.services.recording_deletion import NOT_OWNER, deletable_recording, delete_refusal
    recording = deletable_recording(recording_id, current_user, via_api=True)
    if recording is None:
        return jsonify(api_error('recording_not_found')), 404
    refusal = delete_refusal(current_user, recording, via_api=True)
    if refusal == NOT_OWNER:
        return jsonify(api_error('delete_owner_only')), 403
    if refusal:
        return jsonify(api_error('deletion_not_allowed')), 403

    # Same deletion as the web app: storage-aware media removal, snippets and
    # jobs first (NOT NULL recording_id), webhook, export and speaker cleanup.
    from src.services.recording_deletion import delete_recording_completely, cleanup_orphaned_speakers_quietly
    try:
        delete_recording_completely(recording)
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"API v1 delete failed for recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('recording_delete_failed')), 500
    cleanup_orphaned_speakers_quietly()

    return jsonify({'success': True, 'message': translate('server.apiMessage.recordingDeleted')})


@api_v1_bp.route('/recordings/<int:recording_id>/delete-audio', methods=['POST'])
@require_scope('delete')
@login_required
@audit.emits('recording.audio.deleted')
def delete_recording_audio(recording_id):
    """Delete a recording's media file and keep its transcript, summary and notes."""
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404
    if not is_owner(recording, current_user):
        return jsonify(api_error('delete_owner_only')), 403
    from src.services.recording_deletion import may_delete_recordings
    if not may_delete_recordings(current_user):
        return jsonify(api_error('deletion_not_allowed')), 403
    if recording.audio_deleted_at:
        return jsonify(api_error('audio_already_removed')), 409
    if recording.status not in SETTLED_STATUSES:
        return jsonify(api_error('audio_remove_while_processing')), 409

    from src.services.retention import remove_recording_audio
    remove_recording_audio(recording)
    return jsonify({'success': True, 'audio_deleted_at': recording.audio_deleted_at.isoformat()})


# =============================================================================
# Recording Status
# =============================================================================

@api_v1_bp.route('/recordings/<int:recording_id>/status', methods=['GET'])
@require_scope('read')
@login_required
def get_recording_status(recording_id):
    """Get processing status of a recording."""
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    # The recording's waiting and running jobs, read in one query (#728):
    # its place in the queue while it waits (1 = next), which step it is, a
    # finer stage code, and a real progress number where one exists (chunks
    # finished of a total, or a measured fraction).
    from src.services.job_queue import job_queue
    jobs = job_queue.get_active_jobs(recording_id)
    job = jobs[0] if jobs else None
    waiting = next((j for j in reversed(jobs) if j.status == 'queued'), None)
    queue_position = job_queue.position_of_job(waiting)
    stage = job_queue.stage_of_job(job)
    from src.utils.dates import utc_iso

    return jsonify({
        'id': recording.id,
        'status': recording.status,
        'queue_position': queue_position,
        'stage': stage,
        'processing_stage': job.job_stage() if job else None,
        'stage_detail': job.stage_detail if job and job.status == 'processing' else None,
        'progress': job.progress() if job else None,
        'progress_kind': job.progress_kind_or_default() if job else None,
        'job_started_at': utc_iso(job.started_at) if job else None,
        'cancel_requested': bool(job and job.cancel_requested_at is not None),
        'error_message': recording.error_message if recording.status == 'FAILED' else None,
        'completed_at': recording.completed_at.isoformat() if recording.completed_at else None
    })


# =============================================================================
# Title Regeneration
# =============================================================================

def _effective_diarize():
    """Whether recordings are diarized: the default of the default connector
    (the processing task passes no per-user preference). The default
    connector is the default model saved in System settings, else the
    environment; with no connector the answer is False."""
    try:
        from src.services import asr_config
        connector = asr_config.default_connector()
        return bool(connector and connector.supports_diarization and connector.default_diarize)
    except Exception:
        return False


@api_v1_bp.route('/recordings/<int:recording_id>/regenerate_title', methods=['POST'])
@require_scope('process')
@login_required
@audit.emits('recording.reprocessed')
def api_regenerate_title(recording_id):
    """Regenerate the AI title for a recording based on its existing transcription."""
    from src.api.recordings import regenerate_title
    return regenerate_title(recording_id)


# =============================================================================
# Tag Management
# =============================================================================

def _serialize_v1_tag(tag, *, include_list_meta=False, group_name=None, can_edit=None):
    """Canonical JSON shape for API v1 tag responses."""
    out = {
        'id': tag.id,
        'name': tag.name,
        'color': tag.color,
        'is_group_tag': tag.group_id is not None,
        'group_id': tag.group_id,
        'custom_prompt': tag.custom_prompt,
        'title_prompt': tag.title_prompt,
        'default_language': tag.default_language,
        'default_min_speakers': tag.default_min_speakers,
        'default_max_speakers': tag.default_max_speakers,
        'default_hotwords': tag.default_hotwords,
        'default_initial_prompt': tag.default_initial_prompt,
        'default_transcription_model': tag.default_transcription_model,
        'retention_days': tag.retention_days,
        'protect_from_deletion': bool(tag.protect_from_deletion or tag.retention_days == -1),
        'is_auto_process': bool(tag.is_auto_process),
        'auto_share_on_apply': tag.auto_share_on_apply,
        'share_with_group_lead': tag.share_with_group_lead,
    }
    if include_list_meta:
        out['group_name'] = group_name
        out['can_edit'] = can_edit
    return out


def _auto_processing_enabled():
    from src.api import tags as tags_mod
    return bool(tags_mod.ENABLE_AUTO_PROCESSING or os.environ.get('ENABLE_AUTO_PROCESSING', 'false').lower() == 'true')


@api_v1_bp.route('/tags', methods=['GET'])
@require_scope('read')
@login_required
def list_tags():
    """List available tags (personal + group tags user has access to)."""
    from src.models.organization import GroupMembership

    # Get user's personal tags
    user_tags = Tag.query.filter_by(user_id=current_user.id, group_id=None).order_by(Tag.name).all()

    # Get user's team memberships
    memberships = GroupMembership.query.filter_by(user_id=current_user.id).all()
    team_roles = {m.group_id: m.role for m in memberships}
    team_ids = list(team_roles.keys())

    # Get group tags
    team_tags = []
    if team_ids:
        team_tags = Tag.query.filter(Tag.group_id.in_(team_ids)).order_by(Tag.name).all()

    result = [
        _serialize_v1_tag(tag, include_list_meta=True, group_name=None, can_edit=True)
        for tag in user_tags
    ]
    for tag in team_tags:
        user_role = team_roles.get(tag.group_id, 'member')
        result.append(
            _serialize_v1_tag(
                tag,
                include_list_meta=True,
                group_name=tag.group.name if tag.group else None,
                can_edit=(user_role == 'admin'),
            )
        )

    name = (request.args.get('name') or '').strip().lower()
    if name:
        result = [t for t in result if (t['name'] or '').strip().lower() == name]
    return jsonify({'tags': result})


@api_v1_bp.route('/tags', methods=['POST'])
@require_scope('write')
@login_required
def create_tag():
    """Create a new tag."""
    from src.models.organization import GroupMembership
    from src.api import tags as tags_mod

    data, body_error = json_object_body()
    if body_error:
        return body_error
    # A string of at most 50 characters, stripped, as on the web (#682)
    name, name_error = tags_mod.clean_tag_name(data.get('name'))
    if name_error:
        return name_error
    data['name'] = name
    from src.utils.request_body import PROCESSING_FIELDS, clean_fields, id_fields_error
    fields_error = id_fields_error(data, ('group_id',)) or clean_fields(data, PROCESSING_FIELDS)
    if fields_error:
        return fields_error

    group_id = data.get('group_id')

    # If group tag, verify admin permission
    if group_id:
        membership = GroupMembership.query.filter_by(
            group_id=group_id,
            user_id=current_user.id
        ).first()
        if not membership or membership.role != 'admin':
            return jsonify(api_error('group_tag_create_admin_only')), 403

        # Check for duplicate
        existing = Tag.query.filter_by(name=data['name'], group_id=group_id).first()
        if existing:
            return jsonify(api_error('group_tag_name_exists_for_group')), 400
    else:
        # Check for duplicate personal tag
        existing = Tag.query.filter_by(name=data['name'], user_id=current_user.id, group_id=None).first()
        if existing:
            return jsonify(api_error('tag_name_exists')), 400

    # The check of the web routes
    color_ok, color = tags_mod._validate_tag_color(data.get('color'))
    if not color_ok:
        return jsonify(api_error('invalid_tag_color')), 400

    # Retention & protection alignment: retention_days == -1 means protected from deletion
    retention_days = data.get('retention_days')
    protect_from_deletion = bool(data.get('protect_from_deletion', False))
    if retention_days == -1:
        protect_from_deletion = True
    elif protect_from_deletion and 'retention_days' not in data:
        retention_days = -1

    is_auto_process = bool(data.get('is_auto_process', False))
    auto_process_folder_name = None
    if is_auto_process:
        if not _auto_processing_enabled():
            return jsonify(api_error('auto_processing_disabled')), 400
        if group_id:
            return jsonify(api_error('watch_folder_group_tag_unsupported')), 400
        auto_process_folder_name = tags_mod._sanitize_folder_name(data['name'])

    tag = Tag(
        name=data['name'],
        user_id=current_user.id,
        group_id=group_id,
        color=color or tags_mod._DEFAULT_TAG_COLOR,
        custom_prompt=data.get('custom_prompt'),
        title_prompt=data.get('title_prompt') or None,
        default_language=data.get('default_language') or None,
        default_min_speakers=data.get('default_min_speakers'),
        default_max_speakers=data.get('default_max_speakers'),
        default_hotwords=(data.get('default_hotwords') or '').strip() or None,
        default_initial_prompt=(data.get('default_initial_prompt') or '').strip() or None,
        default_transcription_model=(data.get('default_transcription_model') or '').strip() or None,
        retention_days=retention_days,
        protect_from_deletion=protect_from_deletion,
        is_auto_process=is_auto_process,
        auto_process_folder_name=auto_process_folder_name,
    )

    from src.services.retention import retention_scope_refusal
    refusal = retention_scope_refusal(tag)
    if refusal is not None:
        return refusal

    db.session.add(tag)
    db.session.commit()

    if is_auto_process:
        tags_mod._ensure_auto_process_folder(tag, current_user)

    return jsonify(_serialize_v1_tag(tag)), 201


@api_v1_bp.route('/tags/<int:tag_id>', methods=['PUT'])
@require_scope('write')
@login_required
def update_tag(tag_id):
    """Update a tag."""
    from src.models.organization import GroupMembership
    from src.api import tags as tags_mod

    tag = db.session.get(Tag, tag_id)
    if not tag:
        return jsonify(api_error('tag_not_found')), 404

    # Check permission
    if tag.group_id:
        membership = GroupMembership.query.filter_by(
            group_id=tag.group_id,
            user_id=current_user.id
        ).first()
        if not membership or membership.role != 'admin':
            return jsonify(api_error('group_tag_edit_admin_only')), 403
    else:
        if tag.user_id != current_user.id:
            return jsonify(api_error('permission_denied')), 403

    data, body_error = json_object_body()
    if body_error:
        return body_error
    if not data:
        return jsonify(api_error('no_data_provided')), 400
    if 'name' in data:
        # A string of at most 50 characters, stripped, as on the web (#682)
        name, name_error = tags_mod.clean_tag_name(data['name'])
        if name_error:
            return name_error
        data['name'] = name
    from src.utils.request_body import PROCESSING_FIELDS, clean_fields, id_fields_error
    fields_error = id_fields_error(data, ('group_id',)) or clean_fields(data, PROCESSING_FIELDS)
    if fields_error:
        return fields_error
    # The check of the web routes
    color_ok, color = tags_mod._validate_tag_color(data.get('color'))
    if not color_ok:
        return jsonify(api_error('invalid_tag_color')), 400
    from src.services.auto_shares import (regroup_error, regroup_name_error, share_scope_refusal,
                                          share_settings_scope_refusal, sharing_state, sync_source_shares)
    from src.services.retention import keep_as_before, retention_scope_refusal, retention_state, states_of_others
    before = sharing_state(tag)
    retention_before = retention_state(tag)
    kept_before = states_of_others(tag, current_user)

    if 'group_id' in data:
        # The rule of the web app: an admin of the new group, and each
        # recording that carries the tag allows a group tag (#578, #579)
        new_group_id = data['group_id'] or None
        if str(new_group_id or '') != str(tag.group_id or ''):
            name_error = regroup_name_error(tag, new_group_id, data.get('name') or tag.name)
            if name_error:
                return jsonify(api_error(name_error)), 400
            error_key = regroup_error(tag, new_group_id, current_user)
            if error_key:
                return jsonify(api_error(error_key)), 403
            tag.group_id = new_group_id
    if 'auto_share_on_apply' in data and tag.group_id:
        tag.auto_share_on_apply = bool(data['auto_share_on_apply'])
    if 'share_with_group_lead' in data and tag.group_id:
        tag.share_with_group_lead = bool(data['share_with_group_lead'])
    if 'name' in data:
        tag.name = data['name']
    if 'color' in data:
        tag.color = color or tags_mod._DEFAULT_TAG_COLOR
    if 'custom_prompt' in data:
        tag.custom_prompt = data['custom_prompt']
    if 'title_prompt' in data:
        tag.title_prompt = data['title_prompt'] or None
    if 'default_language' in data:
        tag.default_language = data['default_language'] or None
    if 'default_min_speakers' in data:
        tag.default_min_speakers = data['default_min_speakers']
    if 'default_max_speakers' in data:
        tag.default_max_speakers = data['default_max_speakers']
    if 'default_hotwords' in data:
        tag.default_hotwords = (data['default_hotwords'] or '').strip() or None
    if 'default_initial_prompt' in data:
        tag.default_initial_prompt = (data['default_initial_prompt'] or '').strip() or None
    if 'default_transcription_model' in data:
        tag.default_transcription_model = (data['default_transcription_model'] or '').strip() or None
    if 'retention_days' in data:
        retention_days = data['retention_days']
        if retention_days == -1:
            tag.retention_days = -1
            tag.protect_from_deletion = True
        else:
            tag.retention_days = retention_days if retention_days else None
            if 'protect_from_deletion' not in data:
                tag.protect_from_deletion = False
    if 'protect_from_deletion' in data:
        protect = bool(data['protect_from_deletion'])
        tag.protect_from_deletion = protect
        if protect and 'retention_days' not in data:
            tag.retention_days = -1
        elif not protect and 'retention_days' not in data and tag.retention_days == -1:
            tag.retention_days = None

    auto_process_changed = False
    if 'is_auto_process' in data:
        new_value = bool(data['is_auto_process'])
        if new_value and not tag.is_auto_process:
            if not _auto_processing_enabled():
                return jsonify(api_error('auto_processing_disabled')), 400
            if tag.group_id:
                return jsonify(api_error('watch_folder_group_tag_unsupported')), 400
            if not tag.auto_process_folder_name:
                tag.auto_process_folder_name = tags_mod._sanitize_folder_name(tag.name)
            tag.is_auto_process = True
            auto_process_changed = True
        elif not new_value and tag.is_auto_process:
            tag.is_auto_process = False
            auto_process_changed = True

    try:
        db.session.flush()
        # A new group or new share settings: the shares follow, as in the web app (#586)
        _removed, created = sync_source_shares(tag, before, user=current_user)
        refusal = (share_scope_refusal(created) or share_settings_scope_refusal(tag, before)
                   or retention_scope_refusal(tag, retention_before))
        if refusal is not None:
            db.session.rollback()
            return refusal
        # The recordings of others are kept as long as before
        keep_as_before(kept_before)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify(api_error('tag_name_exists')), 400

    if auto_process_changed:
        if tag.is_auto_process:
            tags_mod._ensure_auto_process_folder(tag, current_user)
        else:
            tags_mod._remove_auto_process_folder(tag, current_user)

    return jsonify({'success': True, 'tag': _serialize_v1_tag(tag)})


@api_v1_bp.route('/tags/<int:tag_id>', methods=['DELETE'])
@require_scope('delete')
@login_required
def delete_tag(tag_id):
    """Delete a tag."""
    from src.models.organization import GroupMembership

    tag = db.session.get(Tag, tag_id)
    if not tag:
        return jsonify(api_error('tag_not_found')), 404

    # Check permission
    if tag.group_id:
        membership = GroupMembership.query.filter_by(
            group_id=tag.group_id,
            user_id=current_user.id
        ).first()
        if not membership or membership.role != 'admin':
            return jsonify(api_error('group_tag_delete_admin_only')), 403
    else:
        if tag.user_id != current_user.id:
            return jsonify(api_error('permission_denied')), 403

    # The tag's rows on recordings go with it (cascade), as on the web route
    from src.services.auto_shares import drop_stale_auto_shares
    from src.services.retention import keep_as_before, states_of_others
    recording_ids = [rt.recording_id for rt in tag.recording_associations]
    kept_before = states_of_others(tag, current_user)
    db.session.delete(tag)
    # Shares the tag made end with it (#570, #582)
    drop_stale_auto_shares(recording_ids=recording_ids)
    # The recordings of others are kept as long as before
    keep_as_before(kept_before)
    db.session.commit()

    return jsonify({'success': True, 'message': translate('server.apiMessage.tagDeleted')})



@api_v1_bp.route('/recordings/<int:recording_id>/tags', methods=['POST'])
@require_scope('write')
@login_required
def add_tags_to_recording(recording_id):
    """Add tag(s) to a recording by the rule of the web app: a personal tag of
    the caller's own needs view access, a group tag the group rule (edit
    access); a group tag that shares the recording also needs the share
    scope on a scoped token."""
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    data, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    # The same rule as PUT: a list of integer ids, a boolean is not one (#657)
    tag_ids = data.get('tag_ids')
    if tag_ids is not None and not is_int_list(tag_ids):
        return jsonify({'error': translate('server.apiError.invalid_tag_ids_list'), 'code': 'invalid_parameter'}), 400
    if not tag_ids:
        # Support single tag_id for backward compatibility
        tag_id = data.get('tag_id')
        if tag_id is None:
            return jsonify(api_error('tag_ids_required')), 400
        if not is_db_id(tag_id):
            return jsonify({'error': translate('server.apiError.invalid_integer_value'), 'code': 'invalid_parameter'}), 400
        tag_ids = [tag_id]

    # One rule for every path that puts a tag on a recording
    # (src/services/tag_apply.py)
    from src.services.tag_apply import attach_tags, share_scope_refusal, tag_apply_error
    tags_by_id = {
        t.id: t for t in Tag.query.filter(Tag.id.in_(set(tag_ids))).all()
    } if tag_ids else {}
    errors = []
    wanted = []
    for tag_id in tag_ids:
        tag = tags_by_id.get(tag_id)
        problem = tag_apply_error(current_user, recording, tag)
        if problem == 'tag_not_found':
            errors.append(f'Tag {tag_id} not found')
        elif problem:
            errors.append(f'No access to tag {tag_id}')
        else:
            wanted.append(tag)

    # A tag that would share the recording, now or when processing
    # completes, needs the share scope; nothing has changed yet
    refusal = share_scope_refusal(wanted, recording=recording)
    if refusal is not None:
        return refusal

    from src.services.retention import DeleteScopeWatch
    watch = DeleteScopeWatch()
    watch.note(recording)
    added_tags = [{'id': tag.id, 'name': tag.name} for tag in attach_tags(
        recording, wanted, by_owner=is_owner(recording, current_user))]
    refusal = watch.refusal()
    if refusal is not None:
        db.session.rollback()
        return refusal

    db.session.commit()

    return jsonify({
        'success': True,
        'added_tags': added_tags,
        'errors': errors if errors else None
    })


@api_v1_bp.route('/recordings/<int:recording_id>/tags', methods=['PUT'])
@require_scope('write')
@login_required
def replace_recording_tags(recording_id):
    """Set the recording's tags to exactly tag_ids, in that order.

    The rules of adding and removing one tag apply (src/services/tag_apply.py):
    a new tag needs tag_apply_error, and a visible tag left out is removed
    when tag_remove_error allows it. A visible tag the caller may not remove
    stays, and so do the tags the caller cannot see (another user's personal
    tags, and a group tag of a group the caller is not in, which the
    recording's owner removes with DELETE). A visible tag already on the recording may be listed to keep it.
    An unknown or forbidden id refuses the whole request. Without edit access
    the order of the tags already on the recording stays, as on the web
    reorder route, and new tags go after them.
    """
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify({'error': translate('server.apiError.recording_not_found'), 'code': 'not_found'}), 404
    data, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    tag_ids = data.get('tag_ids')
    if not is_int_list(tag_ids):
        return jsonify({'error': translate('server.apiError.invalid_tag_ids_list'), 'code': 'invalid_parameter'}), 400
    from src.services.tag_apply import attach_tags, detach_tags, share_scope_refusal, tag_apply_error, tag_remove_error
    visible = {t.id for t in recording.get_visible_tags(current_user)}
    current = RecordingTag.query.filter_by(recording_id=recording_id).order_by(RecordingTag.order).all()
    current_ids = [rt.tag_id for rt in current]
    tags_by_id = {
        t.id: t for t in Tag.query.filter(Tag.id.in_(set(tag_ids))).all()
    } if tag_ids else {}
    wanted, bad = [], []
    for tag_id in dict.fromkeys(tag_ids):
        tag = tags_by_id.get(tag_id)
        if tag_id in visible and tag_id in current_ids:
            wanted.append(tag)  # kept, not put on
        elif tag_apply_error(current_user, recording, tag):
            bad.append(tag_id)
        else:
            wanted.append(tag)
    if bad:
        return jsonify({'error': translate('server.apiError.forbidden_tag_ids'), 'code': 'invalid_parameter',
                        'tag_ids': bad}), 400

    wanted_ids = {t.id for t in wanted}
    added = [t for t in wanted if t.id not in current_ids]
    left_out = [rt.tag for rt in current if rt.tag_id in visible and rt.tag_id not in wanted_ids]
    removable = [t for t in left_out if not tag_remove_error(current_user, recording, t)]

    refusal = share_scope_refusal(added, recording=recording)
    if refusal is not None:
        return refusal

    from src.services.retention import DeleteScopeWatch
    watch = DeleteScopeWatch()
    watch.note(recording)
    # Added first, so a share that a removed group tag gave and an added one
    # still gives is kept (#570, #582)
    attach_tags(recording, added, by_owner=is_owner(recording, current_user))
    removed = [t.id for t in detach_tags(recording, removable)]
    db.session.flush()
    refusal = watch.refusal()
    if refusal is not None:
        db.session.rollback()
        return refusal
    rows = RecordingTag.query.filter_by(recording_id=recording_id).order_by(RecordingTag.order).all()
    if has_recording_access(recording, current_user, require_edit=True):
        # The listed tags in their order, then the tags that stay
        by_id = {rt.tag_id: rt for rt in rows}
        ordered = [by_id[t.id] for t in wanted] + [rt for rt in rows if rt.tag_id not in wanted_ids]
        for order, rt in enumerate(ordered, 1):
            rt.order = order
        rows = ordered
    db.session.commit()
    return jsonify({
        'tags': [{'id': rt.tag.id, 'name': rt.tag.name, 'color': rt.tag.color} for rt in rows
                 if rt.tag_id in visible or rt.tag_id in wanted_ids],
        'added': [t.id for t in added],
        'removed': removed,
    })


@api_v1_bp.route('/recordings/<int:recording_id>/tags/<int:tag_id>', methods=['DELETE'])
@require_scope('write')
@login_required
def remove_tag_from_recording(recording_id, tag_id):
    """Remove a tag from a recording, by the rule of the web app: a personal
    tag by its owner with view access, a group tag by the group rule or by
    the recording's owner."""
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    from src.services.tag_apply import detach_tags, tag_remove_error
    tag = db.session.get(Tag, tag_id)
    error_key = tag_remove_error(current_user, recording, tag)
    if error_key == 'tag_not_found':
        return jsonify(api_error('tag_not_on_recording')), 404
    if error_key:
        return jsonify(api_error(error_key)), 403

    from src.services.retention import DeleteScopeWatch
    watch = DeleteScopeWatch()
    watch.note(recording)
    # The shares the tag gave end with it (#570, #582)
    if not detach_tags(recording, [tag]):
        return jsonify(api_error('tag_not_on_recording')), 404
    refusal = watch.refusal()
    if refusal is not None:
        db.session.rollback()
        return refusal
    db.session.commit()

    return jsonify({'success': True, 'message': translate('server.apiMessage.tagRemoved')})


# =============================================================================
# Folder Management
#
# These endpoints delegate to the existing web handlers in src/api/folders.py
# so permission semantics (group folders, member vs admin) match the web UI
# exactly. The web handlers already return jsonified, API-shaped responses
# (`folder.to_dict()` for success, `{"error": "..."}` for errors), so the
# delegation produces clean API output.
#
# Contract dependency: the v1 API's response shape on these routes is whatever
# the corresponding handler in folders.py returns. Changing those return
# shapes silently changes this API. A future cleanup should extract a
# services/folder.py layer that returns data dicts, with both the web and v1
# endpoints thin-wrapping with jsonify; that decouples the API contract from
# the web response framing.
# =============================================================================

@api_v1_bp.route('/folders', methods=['GET'])
@require_scope('read')
@login_required
def list_folders():
    """List folders the user can access (personal + group folders)."""
    from src.api.folders import get_folders as _web_get_folders
    return _web_get_folders()


@api_v1_bp.route('/folders', methods=['POST'])
@require_scope('write')
@login_required
def create_folder():
    """Create a new folder. Accepts the same JSON body as the web endpoint."""
    from src.api.folders import create_folder as _web_create_folder
    return _web_create_folder()


@api_v1_bp.route('/folders/<int:folder_id>', methods=['GET'])
@require_scope('read')
@login_required
def get_folder(folder_id):
    """Get a single folder by id."""
    from src.models.organization import Folder, GroupMembership
    from src.services.folder_assign import folders_disabled_refusal

    refusal = folders_disabled_refusal()
    if refusal is not None:
        return refusal
    folder = db.session.get(Folder, folder_id)
    if not folder:
        return jsonify(api_error('folder_not_found')), 404

    # Personal folders: must own it. Group folders: must be a member.
    if folder.group_id is None:
        if folder.user_id != current_user.id:
            return jsonify(api_error('permission_denied')), 403
    else:
        membership = GroupMembership.query.filter_by(
            user_id=current_user.id, group_id=folder.group_id
        ).first()
        if not membership:
            return jsonify(api_error('permission_denied')), 403

    from src.services.folder_tree import subtree_recording_count
    folder_dict = folder.to_dict(total_recording_count=subtree_recording_count(folder))
    if folder.group_id is None:
        folder_dict['can_edit'] = True
    else:
        membership = GroupMembership.query.filter_by(
            user_id=current_user.id, group_id=folder.group_id
        ).first()
        folder_dict['can_edit'] = bool(membership and membership.role == 'admin')
    return jsonify(folder_dict)


@api_v1_bp.route('/folders/<int:folder_id>', methods=['PATCH', 'PUT'])
@require_scope('write')
@login_required
def update_folder(folder_id):
    """Update a folder. Same JSON body as the web endpoint."""
    from src.api.folders import update_folder as _web_update_folder
    return _web_update_folder(folder_id)


@api_v1_bp.route('/folders/<int:folder_id>', methods=['DELETE'])
@require_scope('delete')
@login_required
def delete_folder(folder_id):
    """Delete a folder. Recordings in it are unassigned."""
    from src.api.folders import delete_folder as _web_delete_folder
    return _web_delete_folder(folder_id)


# =============================================================================
# Transcription Connector & Model Discovery
# =============================================================================

@api_v1_bp.route('/transcription', methods=['GET'])
@require_scope('read')
@login_required
def get_transcription_info():
    """
    Return information about the active transcription connector so API
    clients can know which fields are accepted and which model values are
    valid for `transcription_model` overrides.

    Response shape:
      {
        "connector": "openai_transcribe",
        "capabilities": {
          "diarization": true,
          "speaker_count_control": false,
          "hotwords": true,
          "initial_prompt": true,
          "timestamps": true,
          "language_detection": true,
          "chunking": false
        },
        "models": [
          {"value": "gpt-4o-transcribe-diarize", "label": "GPT-4o Diarize"},
          ...
        ],
        "default_model": "gpt-4o-transcribe-diarize"
      }
    """
    from src.config.app_config import (
        USE_NEW_TRANSCRIPTION_ARCHITECTURE,
        USE_ASR_ENDPOINT,
    )

    connector_name = None
    connector = None
    default_profile = None
    # Without a connector the provider capabilities are off. The deprecated
    # flag decides only with USE_NEW_TRANSCRIPTION_ARCHITECTURE=false.
    legacy_asr = USE_ASR_ENDPOINT and not USE_NEW_TRANSCRIPTION_ARCHITECTURE
    capabilities = {
        'diarization': legacy_asr,
        'speaker_count_control': legacy_asr,
        'hotwords': legacy_asr,
        'initial_prompt': legacy_asr,
        'timestamps': True,
        'language_detection': True,
        'chunking': False,
    }

    # The global capabilities describe what a transcription with no explicit
    # choice gets: the explicitly marked default profile, else the environment.
    try:
        from src.services import asr_config
        default_profile_id = asr_config.default_profile_id()
        if default_profile_id:
            default_profile = asr_config.get_model(default_profile_id)
    except Exception as e:  # noqa: BLE001
        current_app.logger.warning(f"Could not read the default ASR profile: {e}")

    if default_profile is not None:
        connector_name = default_profile['connector']
        capabilities = default_profile['capabilities']
        try:
            from src.services import asr_config
            connector, _ = asr_config.resolve_asr_connector(default_profile['id'])
        except Exception as e:  # noqa: BLE001
            current_app.logger.warning(f"Could not build the default ASR connector: {e}")
    elif USE_NEW_TRANSCRIPTION_ARCHITECTURE:
        try:
            from src.services import asr_config
            # No default profile here, so this is the environment connector,
            # or None when the environment configures no service.
            connector = asr_config.default_connector()
            if connector:
                connector_name = asr_config.default_connector_name()
                capabilities = {
                    'diarization': connector.supports_diarization,
                    'speaker_count_control': connector.supports_speaker_count_control,
                    'hotwords': connector.supports_hotwords,
                    'initial_prompt': connector.supports_initial_prompt,
                    'timestamps': True,
                    'language_detection': True,
                    'chunking': connector.supports_chunking,
                }
        except Exception as e:  # noqa: BLE001
            current_app.logger.warning(f"Could not read connector capabilities: {e}")

    # Visible configured profiles, with their connector and capabilities. Empty
    # when nothing is configured, so the environment default is used.
    try:
        from src.services import asr_config
        models = [
            {
                'value': model['id'],
                'label': model['label'],
                'connector': model['connector'],
                'capabilities': model['capabilities'],
            }
            for model in asr_config.visible_models()
        ]
    except Exception:  # noqa: BLE001
        models = []

    # The model a transcription with no tag, folder or request choice uses:
    # the default profile, else the connector's own configured model.
    from src.services.transcription_defaults import resolve_transcription_model
    default_model = (resolve_transcription_model(None)
                     or (getattr(connector, 'model', None) if connector else None)
                     or None)

    return jsonify({
        'connector': connector_name,
        'capabilities': capabilities,
        'models': models,
        'default_model': default_model,
    })


# =============================================================================
# Speaker Management
# =============================================================================

@api_v1_bp.route('/speakers', methods=['GET'])
@require_scope('read')
@login_required
def list_speakers():
    """List all speakers for the current user. ?email= filters by address."""
    query = Speaker.query.filter_by(user_id=current_user.id)
    email = (request.args.get('email') or '').strip().lower()
    if email:
        query = query.filter(db.func.lower(Speaker.email) == email)
    speakers = query.order_by(Speaker.use_count.desc(), Speaker.last_used.desc()).all()
    # A diarization label (SPEAKER_00) is never listed as a speaker.
    return jsonify({'speakers': [_speaker_item(s) for s in speakers
                                 if not is_generic_speaker_label(s.name)]})


_EMAIL = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


def _speaker_item(s):
    try:
        aliases = json.loads(s.aliases) if s.aliases else []
    except (TypeError, ValueError):
        aliases = []
    changed = s.updated_at or s.created_at
    return {
        'id': s.id,
        'name': s.name,
        'use_count': s.use_count,
        'last_used': s.last_used.isoformat() if s.last_used else None,
        'confidence_score': s.confidence_score,
        'has_voice_profile': s.average_embedding is not None,
        'email': s.email,
        'aliases': aliases if isinstance(aliases, list) else [],
        'updated_at': changed.strftime('%Y-%m-%dT%H:%M:%S.%fZ') if changed else None,
    }


def _speaker_contact_fields(data, speaker):
    """Apply email and aliases from a request body; returns the server.apiError
    key of the problem, or None."""
    if 'email' in data:
        email = data['email']
        if email is None or (isinstance(email, str) and not email.strip()):
            speaker.email = None
        elif isinstance(email, str) and len(email.strip()) <= 320 and _EMAIL.match(email.strip()):
            speaker.email = email.strip().lower()
        else:
            return 'invalid_speaker_email'
    if 'aliases' in data:
        aliases = data['aliases']
        if aliases is None:
            aliases = []
        if not isinstance(aliases, list) or not all(isinstance(a, str) for a in aliases):
            return 'invalid_speaker_aliases'
        clean, seen = [], set()
        for alias in aliases:
            alias = alias.strip()
            if not alias:
                continue
            if len(alias) > 100:
                return 'speaker_alias_too_long'
            if alias.lower() not in seen:
                seen.add(alias.lower())
                clean.append(alias)
        if len(clean) > 20:
            return 'too_many_speaker_aliases'
        speaker.aliases = json.dumps(clean) if clean else None
    return None


@api_v1_bp.route('/speakers', methods=['POST'])
@require_scope('write')
@login_required
def create_speaker():
    """Create a new speaker (name, optional email and aliases)."""
    data, body_error = json_object_body()
    if body_error:
        return body_error
    # A non-blank string: "   " is no name, null or a number not one (#680)
    name, name_error = str_field(data, 'name', 'speaker_name_required')
    if name_error:
        return name_error
    if is_generic_speaker_label(name):
        return jsonify({'error': translate('server.apiError.speaker_name_generic'), 'code': 'invalid_parameter'}), 400
    if speaker_name_too_long(name):
        return jsonify({'error': translate('server.apiError.speaker_name_too_long', max=MAX_SPEAKER_NAME_LENGTH),
                        'code': 'invalid_parameter'}), 400

    # Check if already exists
    existing = Speaker.query.filter_by(user_id=current_user.id, name=name).first()
    if existing:
        return jsonify(api_error('speaker_name_taken')), 400

    speaker = Speaker(
        name=name,
        user_id=current_user.id,
        use_count=0,
        created_at=datetime.utcnow()
    )
    problem = _speaker_contact_fields(data, speaker)
    if problem:
        return jsonify({'error': translate(f'server.apiError.{problem}'), 'code': 'invalid_parameter'}), 400
    db.session.add(speaker)
    db.session.commit()

    item = _speaker_item(speaker)
    item['created_at'] = speaker.created_at.isoformat()
    return jsonify(item), 201


@api_v1_bp.route('/speakers/identify', methods=['POST'])
@require_scope('voice')
@login_required
def identify_voices():
    """Match voice embeddings from the client against the owner's voice profiles (#705).

    Request body: {"embeddings": {"<key>": [numbers], ...}, "dimension": 256, "space_id": 1}
    (dimension and space_id optional). Answer: {"space_id", "dimension",
    "matches": {"<key>": {"speaker_id", "name"} or null}}.

    src/services/voice_identify.py holds the rules. Nothing of the request
    body is stored or logged; one audit event holds the token id and the
    number of embeddings.
    """
    from src.services import voice_identify
    from src.utils.token_auth import current_api_token
    api_token = current_api_token()
    count = None
    try:
        voice_identify.check_access(current_user, api_token)
        data, body_error = json_object_body()
        if body_error:
            return body_error
        vectors, dimension, space_id = voice_identify.parse_request(data)
        count = len(vectors)
        result = voice_identify.identify(current_user.id, vectors, dimension, space_id)
    except voice_identify.VoiceIdentifyRefused as e:
        if count is not None:
            # The embeddings were read and then refused (another space).
            audit.record('voice.identified', outcome='failed',
                         details={'token_id': api_token.id, 'count': count})
        return jsonify(api_error(e.code, **e.params)), e.status
    audit.record('voice.identified', details={'token_id': api_token.id, 'count': count})
    return jsonify(result)


@api_v1_bp.route('/speakers/<int:speaker_id>', methods=['PUT'])
@require_scope('write')
@login_required
def update_speaker(speaker_id):
    """Update a speaker's name, email or aliases. A new name reaches every
    recording the speaker appears in, as in Speaker Management."""
    speaker = db.session.get(Speaker, speaker_id)
    if not speaker:
        return jsonify(api_error('speaker_not_found')), 404

    if speaker.user_id != current_user.id:
        return jsonify(api_error('permission_denied')), 403

    data, body_error = json_object_body()
    if body_error:
        return body_error
    if not data:
        return jsonify(api_error('no_data_provided')), 400

    problem = _speaker_contact_fields(data, speaker)
    if problem:
        db.session.rollback()
        return jsonify({'error': translate(f'server.apiError.{problem}'), 'code': 'invalid_parameter'}), 400

    renamed = {}
    if 'name' in data:
        # A non-blank string; null or a number is refused, not stripped (#680)
        new_name, name_error = str_field(data, 'name', 'speaker_name_empty')
        if name_error:
            db.session.rollback()
            return jsonify({'error': translate('server.apiError.speaker_name_empty'), 'code': 'invalid_parameter'}), 400
        if is_generic_speaker_label(new_name):
            db.session.rollback()
            return jsonify({'error': translate('server.apiError.speaker_name_generic'), 'code': 'invalid_parameter'}), 400
        if speaker_name_too_long(new_name):
            db.session.rollback()
            return jsonify({'error': translate('server.apiError.speaker_name_too_long', max=MAX_SPEAKER_NAME_LENGTH),
                            'code': 'invalid_parameter'}), 400
        if new_name != speaker.name:
            clash = Speaker.query.filter_by(user_id=current_user.id, name=new_name).first()
            if clash and clash.id != speaker.id:
                db.session.rollback()
                return jsonify({'error': translate('server.apiError.speaker_name_exists', name=new_name),
                                'code': 'conflict'}), 409
            from src.services.speaker_merge import rename_speaker_in_recordings
            old_name = speaker.name
            speaker.name = new_name
            _, renamed = rename_speaker_in_recordings(current_user.id, old_name, new_name,
                                                      speaker_id=speaker.id, new_speaker_id=speaker.id)
    elif not any(k in data for k in ('email', 'aliases')):
        return jsonify({'error': translate('server.apiError.speaker_nothing_to_change'), 'code': 'invalid_parameter'}), 400

    db.session.commit()
    if renamed:
        from src.services.speaker_merge import refresh_renamed_recordings
        refresh_renamed_recordings(renamed)

    return jsonify({'success': True, 'speaker': _speaker_item(speaker)})


@api_v1_bp.route('/speakers/<int:speaker_id>', methods=['DELETE'])
@require_scope('delete')
@login_required
def delete_speaker(speaker_id):
    """Delete a speaker."""
    speaker = db.session.get(Speaker, speaker_id)
    if not speaker:
        return jsonify(api_error('speaker_not_found')), 404

    if speaker.user_id != current_user.id:
        return jsonify(api_error('permission_denied')), 403

    db.session.delete(speaker)
    db.session.commit()

    return jsonify({'success': True, 'message': translate('server.apiMessage.speakerDeleted')})


@api_v1_bp.route('/recordings/<int:recording_id>/speakers', methods=['GET'])
@require_scope('read')
@login_required
@audit.access('recording.content.read', dedup=audit.DEDUP_VIEW, details={'part': 'speakers'})
@_conditional('k')
def get_recording_speakers(recording_id):
    """Get speakers in a recording with suggestions."""
    from src.services.speaker_embedding_matcher import find_matching_speakers

    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    # One entry per person in the transcript: the diarization label (when
    # known), the name it was given and the linked saved speaker. Email only
    # for the speaker's owner (mailr spec G6).
    from src.services.transcript_segments import canonical_segments
    speakers_in_recording = []
    entries = {}
    owns = is_owner(recording, current_user)
    owned = {}
    for seg in canonical_segments(recording) or []:
        named = seg['speaker'] if seg['speaker'] and seg['speaker'] != seg['speaker_label'] else None
        key = seg['speaker_id'] or seg['speaker_label'] or seg['speaker'] or 'Unknown'
        entry = entries.get(key)
        if entry is None:
            entry = entries[key] = {
                'label': seg['speaker_label'] or seg['speaker'] or 'Unknown',
                'identified_name': named,
                'speaker_id': seg['speaker_id'],
                'email': None,
                'segment_count': 0,
            }
            speakers_in_recording.append(entry)
        entry['segment_count'] += 1
    if owns:
        ids = [e['speaker_id'] for e in speakers_in_recording if e['speaker_id']]
        if ids:
            owned = {sp.id: sp for sp in Speaker.query.filter(Speaker.id.in_(ids), Speaker.user_id == current_user.id)}
        for entry in speakers_in_recording:
            if entry['speaker_id'] in owned:
                entry['email'] = owned[entry['speaker_id']].email

    # Get voice-based suggestions. speaker_embeddings maps each SPEAKER_XX
    # label to one embedding (any dimension); find_matching_speakers takes a
    # single embedding (plus user_id), compares it within the recording's
    # embedding space and returns a sorted match list with similarity
    # already expressed as a percentage.
    suggestions = {}
    if recording.speaker_embeddings:
        try:
            embeddings_data = (
                json.loads(recording.speaker_embeddings)
                if isinstance(recording.speaker_embeddings, str)
                else recording.speaker_embeddings
            )
            from src.services.voice_profiles import suggestion_threshold
            space_id = recording.speaker_embeddings_space_id
            for label, embedding in embeddings_data.items():
                if not embedding:
                    continue
                matches = find_matching_speakers(embedding, current_user.id,
                                                 threshold=suggestion_threshold(space_id), space_id=space_id)
                suggestions[label] = [{
                    'speaker_id': m['speaker_id'],
                    'name': m['name'],
                    'similarity': m['similarity']
                } for m in matches[:3]]
        except Exception as e:
            current_app.logger.error(f"Error getting speaker suggestions: {e}")

    return jsonify({
        'speakers': speakers_in_recording,
        'suggestions': suggestions
    })


@api_v1_bp.route('/recordings/<int:recording_id>/speakers/assign', methods=['PUT'])
@require_scope('write')
@login_required
@audit.emits('recording.edited')
def assign_speakers(recording_id):
    """
    Assign speaker names to a recording's transcription segments.

    Accepts the same speaker_map format as the web UI, plus convenience
    formats for API callers (plain strings).

    Request body:
    {
        "speaker_map": {
            "SPEAKER_00": "Jane Doe",                       // string shorthand
            "SPEAKER_01": {"name": "Bob", "isMe": false}    // full object
        },
        "regenerate_summary": false
    }
    """

    try:
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user):
            return jsonify(api_error('recording_not_found')), 404

        if not has_recording_access(recording, current_user, require_edit=True):
            return jsonify(api_error('permission_denied')), 403

        from src.services.reprocessing import transcript_edit_error
        edit_error = transcript_edit_error(recording)
        if edit_error:
            return jsonify(api_error(edit_error)), 400

        data, body_error = json_object_body()
        if body_error:
            return body_error
        if not data or 'speaker_map' not in data:
            return jsonify(api_error('speaker_map_required')), 400

        raw_speaker_map = data['speaker_map']
        regenerate_summary = data.get('regenerate_summary', False)

        if not isinstance(raw_speaker_map, dict):
            return jsonify(api_error('invalid_speaker_map')), 400

        # Normalize values to {name, isMe} format (same as web UI expects)
        speaker_map = {}
        for label, value in raw_speaker_map.items():
            if isinstance(value, str):
                speaker_map[label] = {'name': value.strip(), 'isMe': False}
            elif isinstance(value, dict):
                speaker_map[label] = {
                    'name': value.get('name', '').strip() if value.get('name') else '',
                    'isMe': value.get('isMe', False)
                }
            else:
                return jsonify(api_error('invalid_speaker_value_type', label=label)), 400
        if speaker_map_name_too_long(speaker_map):
            return jsonify({'error': translate('server.apiError.speaker_name_too_long', max=MAX_SPEAKER_NAME_LENGTH),
                            'code': 'invalid_parameter'}), 400

        # A new summary uses model time, which needs the process scope, as on
        # POST /recordings/<id>/summarize. Nothing has been changed yet.
        if regenerate_summary:
            from src.utils.token_auth import current_api_token, scope_error_response
            token = current_api_token()
            if token is not None and token.scope_set is not None and 'process' not in token.scope_set:
                return scope_error_response({'process'}, token)

        # Same rename and follow-up steps as the web update_speakers (#412).
        from src.services.speaker_assignment import apply_speaker_names
        result = apply_speaker_names(recording, current_user, speaker_map, regenerate_summary)
        summary_queued = result['summary_queued']
        embeddings_updated = result['embeddings_updated']
        snippets_created = result['snippets_created']

        return jsonify({
            'success': True,
            'message': translate('server.apiMessage.speakersUpdated'),
            'recording': {
                'id': recording.id,
                'title': recording.title,
                'participants': recording.participants,
                'status': recording.status
            },
            'summary_queued': summary_queued,
            'summary_deferred': result['summary_deferred'],
            'embeddings_updated': embeddings_updated,
            'snippets_created': snippets_created
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error assigning speakers for recording {recording_id}: {e}", exc_info=True)
        return jsonify(api_error('unexpected_error')), 500


@api_v1_bp.route('/recordings/<int:recording_id>/speakers/identify', methods=['POST'])
@require_scope('process')
@login_required
def identify_speakers(recording_id):
    """
    Trigger LLM-based auto-identification of speakers from transcript context.
    Returns suggestions only - does not modify the recording.

    Delegates to the web handler so both routes share one implementation.
    ``include_error_detail=False`` keeps this API's generic error body.
    """
    from src.api.recordings import auto_identify_speakers as _web_auto_identify_speakers
    return _web_auto_identify_speakers(recording_id, include_error_detail=False)


# =============================================================================
# Processing Operations
# =============================================================================

@api_v1_bp.route('/recordings/<int:recording_id>/transcribe', methods=['POST'])
@require_scope('process')
@login_required
@audit.emits('recording.reprocessed')
def start_transcription(recording_id):
    """Queue transcription for a recording."""

    # Same rule, checks, clearing and settings as the web reprocess (#412).
    from src.services.reprocessing import queue_transcription_reprocess, ReprocessError, reprocess_error
    recording = db.session.get(Recording, recording_id)
    error = reprocess_error(recording, current_user, denied_key='permission_denied')
    if error:
        return jsonify(api_error(error[0])), error[1]

    data, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    overrides = {
        'min_speakers': data.get('min_speakers'),
        'max_speakers': data.get('max_speakers'),
        'hotwords': data.get('hotwords'),
        'initial_prompt': data.get('initial_prompt'),
        'transcription_model': data.get('transcription_model'),
    }
    if 'language' in data:
        overrides['language'] = data.get('language')
    try:
        job_id = queue_transcription_reprocess(recording, current_user, overrides)
    except ReprocessError as e:
        return jsonify(api_error(e.code)), e.status

    return jsonify({
        'success': True,
        'job_id': job_id,
        'status': 'QUEUED',
        'message': translate('server.apiMessage.transcriptionQueued')
    })


@api_v1_bp.route('/recordings/<int:recording_id>/summarize', methods=['POST'])
@require_scope('process')
@login_required
@audit.emits('recording.reprocessed')
def start_summarization(recording_id):
    """Queue summarization for a recording with optional custom prompt."""

    # Same rule, checks, clearing and parameters as the web reprocess,
    # including prompt_mode and prompt_variables (#412).
    from src.services.reprocessing import queue_summary_reprocess, ReprocessError, reprocess_error
    recording = db.session.get(Recording, recording_id)
    error = reprocess_error(recording, current_user, denied_key='permission_denied')
    if error:
        return jsonify(api_error(error[0])), error[1]

    data, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    try:
        job_id = queue_summary_reprocess(recording, current_user,
                                         custom_prompt=data.get('custom_prompt'),
                                         prompt_mode=data.get('prompt_mode'),
                                         prompt_variables=data.get('prompt_variables'),
                                         additional_instructions=data.get('additional_instructions'))
    except ReprocessError as e:
        return jsonify(api_error(e.code)), e.status

    return jsonify({
        'success': True,
        'job_id': job_id,
        'status': 'QUEUED',
        'message': translate('server.apiMessage.summarizationQueued')
    })


# =============================================================================
# Chat with Recording
# =============================================================================

@api_v1_bp.route('/recordings/<int:recording_id>/chat', methods=['POST'])
@require_scope('process')
@login_required
def chat_with_recording(recording_id):
    """Chat about a recording's content. with_sources: true returns numbered
    sources with segment, time, speaker and a checked quote (mailr spec G9)."""
    from src.services import llm_config
    from src.services.llm import call_chat_completion
    from src.services.citations import parse_sources
    from src.services.recording_chat import build_chat_messages

    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    if not recording.transcription:
        return jsonify(api_error('no_transcription')), 400

    data, body_error = json_object_body()
    if body_error:
        return body_error
    # Stripped; blank or holding NUL is no question (#670)
    message, message_error = checked_question(data.get('message'), api_error('message_required'), v1=True)
    if message_error:
        return jsonify(message_error), 400
    data = dict(data, message=message)
    history, bad_history = checked_history(data.get('conversation_history'), v1=True)
    if bad_history:
        return jsonify(bad_history), 400

    with_sources = data.get('with_sources', False)
    if not isinstance(with_sources, bool):
        return jsonify({'error': translate('server.apiError.invalid_with_sources'), 'code': 'invalid_parameter'}), 400

    # Check if a chat model is available, resolved for this request.
    if not llm_config.is_configured('chat'):
        return jsonify(api_error('chat_unavailable')), 503

    messages, segments = build_chat_messages(recording, current_user, data['message'],
                                             history, with_sources=with_sources)
    try:
        from src.services.llm_settings import get_temperature
        completion = call_chat_completion(messages, temperature=get_temperature('chat'), user_id=current_user.id)
        reply = completion.choices[0].message.content
    except Exception as e:
        log_failure(current_app.logger, 'error', f"Chat error for recording {recording.id}", e)
        return jsonify(api_error('chat_failed')), 500

    sources = []
    if with_sources and segments:
        reply, sources = parse_sources(reply, segments)
    return jsonify({'response': reply, 'sources': sources})


@api_v1_bp.route('/inquire', methods=['POST'])
@require_scope('process')
@login_required
def inquire_v1():
    """Ask a question across recordings (mailr spec G9).

    Body: question, filters {recording_ids, tag_ids, folder_ids, speakers,
    date_from, date_to}, scope (own|shared|all), mode (rag|agent|auto), stream, history.
    """
    import re as _re
    from flask import Response, stream_with_context
    from src.api.inquire import inquire_stream
    from src.services.inquire_agent import agent_enabled
    from src.services.recording_scope import scope_condition
    if not settings_spec.ENABLE_INQUIRE_MODE.read():
        return jsonify({'error': translate('server.apiError.inquire_off'), 'code': 'feature_disabled'}), 403
    body, body_error = json_object_body(optional=True)
    if body_error:
        return body_error
    # Stripped; blank or holding NUL is no question (#670)
    question, question_problem = checked_question(
        body.get('question'),
        {'error': translate('server.apiError.question_required'), 'code': 'invalid_parameter'}, v1=True)
    if question_problem:
        return jsonify(question_problem), 400
    history, bad_history = checked_history(body.get('history'), v1=True)
    if bad_history:
        return jsonify(bad_history), 400
    mode = body.get('mode', 'auto')
    if mode not in ('rag', 'agent', 'auto'):
        return jsonify({'error': translate('server.apiError.invalid_inquire_mode'), 'code': 'invalid_parameter'}), 400
    if mode == 'agent' and not agent_enabled():
        return jsonify({'error': translate('server.apiError.inquire_agent_off'), 'code': 'feature_disabled'}), 403
    scope = body.get('scope', 'own')
    if scope not in ('own', 'shared', 'all'):
        return jsonify({'error': translate('server.apiError.invalid_scope'), 'code': 'invalid_parameter'}), 400
    # Only a missing or null filters is no filter; [], "" or 0 is refused (#668)
    filters = body.get('filters')
    if filters is None:
        filters = {}
    if not isinstance(filters, dict):
        return jsonify({'error': translate('server.apiError.invalid_filters'), 'code': 'invalid_parameter'}), 400
    # The filters in the form of the web routes, with the same checks (#627)
    # recording_ids may hold digit strings: they only narrow the scope below.
    from src.services.assistant_events import FilterError, checked_filters, filter_list
    try:
        wanted_ids = filter_list(filters.get('recording_ids'), 'invalid_recording_ids_list')
        checked = checked_filters({
            'filter_tags': filters.get('tag_ids'),
            'filter_folders': filters.get('folder_ids'),
            'filter_speakers': filters.get('speakers'),
            'filter_date_from': filters.get('date_from'),
            'filter_date_to': filters.get('date_to'),
        })
    except FilterError as e:
        return jsonify(api_error(e.code)), 400

    allowed = [rid for (rid,) in db.session.query(Recording.id).filter(scope_condition(current_user.id, scope))]
    if wanted_ids:
        wanted = {int(r) for r in wanted_ids if str(r).isdigit()}
        allowed = [rid for rid in allowed if rid in wanted]
    if not allowed:
        return jsonify({'answer': 'There are no recordings to search with these filters.', 'citations': [],
                        'mode_used': 'rag', 'steps': 0, 'usage': None})
    data = {
        'message': question,
        'message_history': history,
        'filter_recording_ids': allowed,
        'filter_tags': checked['filter_tags'],
        'filter_folders': checked['filter_folders'],
        'filter_speakers': real_speaker_names(checked['filter_speakers']),
        'filter_date_from': filters.get('date_from'),
        'filter_date_to': filters.get('date_to'),
    }
    mode_used = 'agent' if (mode != 'rag' and agent_enabled()) else 'rag'
    try:
        stream = inquire_stream(current_user, data, mode=mode)
    except FilterError as e:
        return jsonify(api_error(e.code)), 400
    if body.get('stream'):
        return Response(stream_with_context(stream), mimetype='text/event-stream')

    answer, steps, error, keyword_search = [], 0, None, None
    for chunk in stream:
        for line in str(chunk).splitlines():
            if not line.startswith('data: '):
                continue
            try:
                event = json.loads(line[6:])
            except ValueError:
                continue
            if isinstance(event.get('delta'), str):
                answer.append(event['delta'])
            if 'error' in event:
                error = event['error']
            summary = event.get('agent_summary')
            if isinstance(summary, dict) and isinstance(summary.get('steps'), int):
                steps = summary['steps']
            if event.get('search_mode') == 'keyword':
                keyword_search = event.get('degraded_reason')
    text = ''.join(answer)
    if error and not text:
        return jsonify({'error': error, 'code': 'inquire_failed'}), 502

    # [Title @ 12:34](/recordings/412?t=754) -> [1], for recordings the caller can read.
    readable = set(allowed)
    citations, numbers = [], {}
    link = _re.compile(r'\[([^\]]+)\]\(/recordings/(\d+)(?:\?t=(\d+(?:\.\d+)?))?\)')

    def _cite(match):
        rid = int(match.group(2))
        if rid not in readable:
            return match.group(1)
        t = float(match.group(3)) if match.group(3) else None
        key = (rid, t)
        if key not in numbers:
            rec = db.session.get(Recording, rid)
            numbers[key] = len(citations) + 1
            citations.append({'n': numbers[key], 'recording_id': rid, 'title': rec.title if rec else None,
                              'start_time': t, 'quote': None,
                              'url': f'/recordings/{rid}' + (f'?t={match.group(3)}' if match.group(3) else '')})
        return f'[{numbers[key]}]'

    text = link.sub(_cite, text)
    result = {'answer': text, 'citations': citations, 'mode_used': mode_used, 'steps': steps, 'usage': None}
    if keyword_search is not None:
        # The embeddings were unavailable and the search ran as a keyword search (#723).
        result['search_mode'] = 'keyword'
        result['degraded_reason'] = keyword_search
    return jsonify(result)


# =============================================================================
# Calendar Events
# =============================================================================

@api_v1_bp.route('/recordings/<int:recording_id>/events', methods=['GET'])
@require_scope('read')
@login_required
@audit.access('recording.content.read', dedup=audit.DEDUP_VIEW, details={'part': 'events'})
@_conditional('e')
def get_recording_events(recording_id):
    """Get calendar events extracted from a recording."""
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    events = Event.query.filter_by(recording_id=recording_id).all()

    return jsonify({'events': [e.api_dict() for e in events]})


@api_v1_bp.route('/recordings/<int:recording_id>/events/ics', methods=['GET'])
@require_scope('read')
@login_required
@audit.access('recording.content.read', dedup=audit.DEDUP_VIEW, details={'part': 'events_ics'})
def download_events_ics(recording_id):
    """Download all events as ICS file."""

    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    events = Event.query.filter_by(recording_id=recording_id).all()
    if not events:
        return jsonify(api_error('no_events')), 404

    # Same builder as the web download (#412).
    from src.services.calendar import generate_combined_ics
    ics_text = generate_combined_ics(events)

    from flask import Response
    return Response(
        ics_text,
        mimetype='text/calendar',
        headers={'Content-Disposition': f'attachment; filename=events-{recording_id}.ics'}
    )


# =============================================================================
# Audio Download
# =============================================================================

@api_v1_bp.route('/recordings/<int:recording_id>/audio', methods=['GET'])
@require_scope('read')
@login_required
@audit.access(audit.media_event, also=audit.MEDIA_EVENTS)
def download_audio(recording_id):
    """Download or stream audio file."""
    recording = db.session.get(Recording, recording_id)
    if not recording or not has_recording_access(recording, current_user):
        return jsonify(api_error('recording_not_found')), 404

    if recording.audio_deleted_at:
        return jsonify(api_error('audio_deleted')), 404

    if not recording.audio_path:
        return jsonify(api_error('no_audio_file')), 404

    download = request.args.get('download', 'false').lower() == 'true'

    # original_filename is user-controlled at upload time. Path segments,
    # quotes and control characters are removed so they can't reach a confused
    # download dialog or the header; non-ASCII letters are kept and sent as
    # RFC 5987 filename* with an ASCII fallback (#755). This also feeds the S3
    # presigned Content-Disposition below. The extension is the stored
    # format's, since a conversion leaves original_filename as uploaded (#762).
    from src.utils.filenames import (clean_download_name, download_extension,
                                     download_fallback_name, with_download_extension)
    serve_mime = served_media_mime(recording.mime_type or 'audio/mpeg')
    safe_download_name = (clean_download_name(recording.original_filename)
                          or f'recording-{recording_id}')
    ext = download_extension(served_media_mime(recording.mime_type, recording.audio_path),
                             recording.audio_path, safe_download_name)
    safe_download_name = with_download_extension(safe_download_name, ext)
    fallback_name = download_fallback_name(f'recording-{recording_id}', safe_download_name)
    storage = get_storage_service()
    delivery = storage.get_audio_delivery(
        recording.audio_path,
        download=download,
        mime_type=serve_mime,
        download_name=safe_download_name,
        fallback_name=fallback_name,
        is_public=False,
    )

    if delivery.mode == 'redirect_url':
        # The same revision rule as the web route (#720): a range under an
        # earlier revision is refused before the redirect.
        rejection = stale_media_redirect_response(recording, download=download)
        if rejection is not None:
            return rejection
        return redirect(delivery.url, code=302)

    if not delivery.local_path or not os.path.exists(delivery.local_path):
        return jsonify(api_error('audio_file_not_found')), 404

    return recording_media_response(recording, delivery.local_path, serve_mime,
                                    download=download, download_name=safe_download_name)


# =============================================================================
# Batch Operations
# =============================================================================

def _batch_add_tags(recording_ids, tag_ids, needs_edit):
    """The tags a batch PATCH adds, in order (unknown ids left out), and the
    share-scope refusal when one of them would share a recording the batch
    may change, as on the single add (src/services/tag_apply.py). needs_edit
    is True when the batch changes more than tags and per-user fields."""
    from src.services.tag_apply import share_scope_refusal, tag_apply_error
    tags = [tag for tag in (db.session.get(Tag, tag_id) for tag_id in dict.fromkeys(tag_ids)) if tag is not None]
    for recording_id in dict.fromkeys(recording_ids):
        recording = db.session.get(Recording, recording_id)
        if not recording or not has_recording_access(recording, current_user) \
                or (needs_edit and not has_recording_access(recording, current_user, require_edit=True)):
            continue
        allowed = [tag for tag in tags if not tag_apply_error(current_user, recording, tag)]
        refusal = share_scope_refusal(allowed, recording=recording)
        if refusal is not None:
            return refusal, tags
    return None, tags


@api_v1_bp.route('/recordings/batch', methods=['PATCH'])
@require_scope('write')
@login_required
def batch_update_recordings():
    """Batch update multiple recordings."""
    data, body_error = json_object_body()
    if body_error:
        return body_error
    if not data:
        return jsonify(api_error('no_data_provided')), 400

    recording_ids = data.get('recording_ids', [])
    updates = data.get('updates', {})

    if not recording_ids:
        return jsonify(api_error('recording_ids_required')), 400
    # Every id and every update is checked before the first change (#666)
    if not is_int_list(recording_ids):
        return jsonify(api_error('invalid_recording_ids_list')), 400
    if not isinstance(updates, dict):
        return jsonify(api_error('invalid_updates')), 400
    for key in ('add_tag_ids', 'remove_tag_ids'):
        if key in updates and not is_int_list(updates[key]):
            return jsonify(api_error('invalid_tag_ids')), 400
    # The same flag reading as the single PATCH (#665, #674)
    flags, flag_error = flag_fields(updates, PER_USER_FLAGS)
    if flag_error:
        return flag_error
    # Notes are per recording and per user: the same text on every listed
    # recording is refused, before any change. The single PATCH and the
    # notes PUT write them.
    if 'notes' in updates:
        return jsonify(api_error('notes_not_batchable')), 400
    # The per-user fields need view access only, as on the single PATCH
    # (needs_edit_access). Tags follow the rules of the single add and
    # remove, which a view-only recipient may meet (a personal tag of their
    # own). Any other update needs edit access.
    needs_edit = needs_edit_access(updates, view_keys=('add_tag_ids', 'remove_tag_ids'))
    # A tag that would share a recording needs the share scope, checked
    # before the first change
    add_tags = []
    if updates.get('add_tag_ids'):
        tag_refusal, add_tags = _batch_add_tags(recording_ids, updates['add_tag_ids'], needs_edit)
        if tag_refusal is not None:
            return tag_refusal

    # If folder_id is being set on the batch, validate target folder access
    # once up front. The same destination folder applies to every recording
    # in the batch, so the permission check is identical for all of them.
    target = None
    folder_shares_created = 0
    if 'folder_id' in updates:
        new_folder_id = updates['folder_id']
        if new_folder_id is not None and not is_db_id(new_folder_id):
            return jsonify(api_error('invalid_folder_id')), 400
        if new_folder_id is not None:
            # A move into a folder needs folders on; taking recordings out
            # of their folders does not
            from src.services.folder_assign import folders_disabled_refusal
            refusal = folders_disabled_refusal()
            if refusal is not None:
                return refusal
            from src.models.organization import Folder
            from src.services.folder_assign import folder_use_error
            target = db.session.get(Folder, new_folder_id)
            if not target:
                return jsonify(api_error('folder_id_not_found', folderId=new_folder_id)), 404
            error_key = folder_use_error(target, current_user, 'target_folder_access_denied')
            if error_key:
                return jsonify(api_error(error_key)), 403

    recs_by_id = {
        r.id: r for r in Recording.query.options(*deferred_long_columns()).filter(
            Recording.id.in_(set(recording_ids))).all()
    } if recording_ids else {}
    results = []
    from src.services.retention import DeleteScopeWatch
    watch = DeleteScopeWatch()
    for recording_id in recording_ids:
        recording = recs_by_id.get(recording_id)
        if not recording or not has_recording_access(recording, current_user):
            results.append({'id': recording_id, 'success': False, **api_error('not_found')})
            continue

        if needs_edit and not has_recording_access(recording, current_user, require_edit=True):
            results.append({'id': recording_id, 'success': False, **api_error('permission_denied')})
            continue

        if 'folder_id' in updates:
            from src.services.folder_assign import folder_assign_error
            error_key = folder_assign_error(recording, target, current_user, 'target_folder_access_denied')
            if error_key:
                results.append({'id': recording_id, 'success': False, **api_error(error_key)})
                continue

        try:
            if 'folder_id' in updates or add_tags or updates.get('remove_tag_ids'):
                watch.note(recording)
            if 'is_inbox' in flags or 'is_highlighted' in flags:
                # Per user, as on the single PATCH (#599)
                set_user_recording_status(
                    recording, current_user,
                    is_inbox=flags.get('is_inbox'),
                    is_highlighted=flags.get('is_highlighted'),
                    commit=False)
            if 'is_archived' in flags:
                set_user_archived(recording, current_user, flags['is_archived'], commit=False)
            if 'folder_id' in updates:
                # `target` already validated above (None to remove, or a
                # folder the caller may put this recording in). The folder's
                # shares, and the end of the previous folder's (#515, #582).
                from src.services.folder_assign import assign_folder
                folder_shares_created += assign_folder(
                    recording, target, by_owner=is_owner(recording, current_user))

            # Tag additions by the rule of every path that puts a tag on a
            # recording (src/services/tag_apply.py): a tag the caller may not
            # put on this recording is skipped (#578), and a group tag shares
            # the recording as on the single add.
            if add_tags:
                from src.services.tag_apply import attach_tags, tag_apply_error
                attach_tags(recording, [tag for tag in add_tags
                                        if not tag_apply_error(current_user, recording, tag)],
                            by_owner=is_owner(recording, current_user))

            # Tag removals by the rule of the single remove
            # (src/services/tag_apply.py): a personal tag by its owner, a
            # group tag by the group rule or the recording's owner; others
            # are skipped. The shares a
            # removed tag gave end with it (#570, #582).
            if updates.get('remove_tag_ids'):
                from src.services.tag_apply import detach_tags, tag_remove_error
                remove_tags = [db.session.get(Tag, tag_id) for tag_id in dict.fromkeys(updates['remove_tag_ids'])]
                detach_tags(recording, [tag for tag in remove_tags if tag is not None and not tag_remove_error(
                    current_user, recording, tag)])

            if 'folder_id' in updates:
                # Leaving a group folder ends the shares it made (#570, #582)
                from src.services.auto_shares import drop_stale_auto_shares
                drop_stale_auto_shares(recording_ids=[recording_id])

            results.append({'id': recording_id, 'success': True})
        except Exception as e:
            results.append({'id': recording_id, 'success': False,
                            'error': unexpected_error_body(e)['error']})

    # A move that shares a recording needs the share scope on a scoped token,
    # and a tag or move that lets one be deleted earlier the delete scope; a
    # refusal changes none of the recordings.
    from src.services.folder_assign import share_refusal
    refusal = share_refusal(folder_shares_created) or watch.refusal()
    if refusal is not None:
        db.session.rollback()
        return refusal
    db.session.commit()

    success_count = sum(1 for r in results if r['success'])
    return jsonify({
        'success': True,
        'updated': success_count,
        'failed': len(results) - success_count,
        'results': results
    })


@api_v1_bp.route('/recordings/batch', methods=['DELETE'])
@require_scope('delete')
@login_required
@audit.emits('recording.deleted')
def batch_delete_recordings():
    """Batch delete multiple recordings."""
    data, body_error = json_object_body()
    if body_error:
        return body_error
    if not data:
        return jsonify(api_error('no_data_provided')), 400

    recording_ids = data.get('recording_ids', [])
    if not recording_ids:
        return jsonify(api_error('recording_ids_required')), 400
    # A list of ids, every item checked before the first change (#666)
    if not is_int_list(recording_ids):
        return jsonify(api_error('invalid_recording_ids_list')), 400

    from src.services.recording_deletion import (
        MAX_BATCH_DELETE, deletable_recording, delete_refusal, may_delete_recordings)
    if len(recording_ids) > MAX_BATCH_DELETE:
        return jsonify(api_error('bulk_delete_limit', max=MAX_BATCH_DELETE)), 400
    allowed = may_delete_recordings(current_user)
    if not allowed:
        return jsonify(api_error('deletion_not_allowed')), 403

    results = []
    for recording_id in recording_ids:
        recording = deletable_recording(recording_id, current_user, via_api=True)
        if recording is None:
            results.append({'id': recording_id, 'success': False, **api_error('not_found')})
            continue

        if delete_refusal(current_user, recording, via_api=True, allowed=allowed):
            results.append({'id': recording_id, 'success': False, **api_error('permission_denied')})
            continue

        try:
            from src.services.recording_deletion import delete_recording_completely
            delete_recording_completely(recording)
            results.append({'id': recording_id, 'success': True})
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Error deleting recording {recording_id}: {e}")
            results.append({'id': recording_id, 'success': False, **api_error('delete_failed')})

    if any(r['success'] for r in results):
        from src.services.recording_deletion import cleanup_orphaned_speakers_quietly
        cleanup_orphaned_speakers_quietly()

    success_count = sum(1 for r in results if r['success'])
    return jsonify({
        'success': True,
        'deleted': success_count,
        'failed': len(results) - success_count,
        'results': results
    })


@api_v1_bp.route('/recordings/batch/transcribe', methods=['POST'])
@require_scope('process')
@login_required
def batch_transcribe_recordings():
    """Batch queue transcriptions for multiple recordings."""

    data, body_error = json_object_body()
    if body_error:
        return body_error
    if not data:
        return jsonify(api_error('no_data_provided')), 400

    recording_ids = data.get('recording_ids', [])
    if not recording_ids:
        return jsonify(api_error('recording_ids_required')), 400
    # A list of ids, every item checked before the first change (#666)
    if not is_int_list(recording_ids):
        return jsonify(api_error('invalid_recording_ids_list')), 400
    # Same rule, batch cap, checks, clearing and settings as a single reprocess (#412).
    from src.services.reprocessing import (
        batch_size_error, queue_transcription_reprocess, reprocess_error, ReprocessError)
    cap_error = batch_size_error(recording_ids)
    if cap_error:
        return jsonify(cap_error), 400

    recs_by_id = {
        r.id: r for r in Recording.query.options(*deferred_long_columns()).filter(
            Recording.id.in_(set(recording_ids))).all()
    } if recording_ids else {}
    results = []
    for recording_id in recording_ids:
        recording = recs_by_id.get(recording_id)
        error = reprocess_error(recording, current_user, denied_key='permission_denied', missing_key='not_found')
        if error:
            results.append({'id': recording_id, 'success': False, **api_error(error[0])})
            continue

        try:
            job_id = queue_transcription_reprocess(recording, current_user)
            results.append({'id': recording_id, 'success': True, 'job_id': job_id})
        # Every refused recording has its error and code, as the rule's refusals above.
        except ReprocessError as e:
            results.append({'id': recording_id, 'success': False, **api_error(e.code)})
        except Exception as e:
            db.session.rollback()
            results.append({'id': recording_id, 'success': False, **unexpected_error_body(e)})

    success_count = sum(1 for r in results if r['success'])
    return jsonify({
        'success': True,
        'queued': success_count,
        'failed': len(results) - success_count,
        'results': results
    })


# =============================================================================
# Settings
# =============================================================================

@api_v1_bp.route('/settings/auto-summarization', methods=['PUT'])
@require_scope('account')
@login_required
def update_auto_summarization():
    """Toggle auto-summarization for the current user."""
    data, body_error = json_object_body()
    if body_error:
        return body_error

    if 'enabled' not in data:
        return jsonify(api_error('enabled_field_required')), 400

    # "false" is false, not the truthy string it is to bool() (#665)
    enabled = parse_flag(data['enabled'])
    if enabled is None:
        return jsonify(api_error('invalid_boolean_flag', key='enabled')), 400
    current_user.auto_summarization = enabled
    db.session.commit()

    return jsonify({
        'success': True,
        'auto_summarization': current_user.auto_summarization
    })


def _normalize_asr_filename(file_name, uploaded_file):
    raw_name = (file_name or uploaded_file.filename or '').strip()
    raw_name = re.split(r'[/\\]+', raw_name)[-1]
    normalized = secure_filename(raw_name)
    if not normalized:
        normalized = secure_filename(uploaded_file.filename or '') or 'recording.bin'

    stem, extension = os.path.splitext(normalized)
    extension = extension[:20]
    max_stem = max(1, 180 - len(extension))
    return f'{stem[:max_stem]}{extension}'


def _asr_meeting_date(raw_date):
    if raw_date is None or str(raw_date).strip() == '':
        return None
    try:
        timestamp = float(raw_date)
        if not math.isfinite(timestamp) or timestamp < 0:
            return None
        # ASR documents only "epoch time". Accept both common units.
        if timestamp > 100_000_000_000:
            timestamp /= 1000
        parsed = datetime.fromtimestamp(timestamp, tz=timezone.utc)
        return parsed.isoformat().replace('+00:00', 'Z')
    except (ValueError, TypeError, OSError, OverflowError):
        return None


_ASR_RATE_UNITS_PER_MINUTE = 520
_ASR_MIN_REQUEST_COST = 52


def _asr_upload_rate_cost():
    """Bound both requests and declared MiB with one pre-parse IP bucket."""
    content_length = request.content_length
    if content_length is None:
        return _ASR_RATE_UNITS_PER_MINUTE
    declared_mib = max(1, math.ceil(content_length / (1024 * 1024)))
    return max(_ASR_MIN_REQUEST_COST, declared_mib)


@api_v1_bp.route('/integrations/asr-voice-recorder/upload', methods=['POST'])
@require_scope('upload')
@rate_limit(f'{_ASR_RATE_UNITS_PER_MINUTE} per minute', cost=_asr_upload_rate_cost)
def upload_from_asr_voice_recorder():
    """Accept an ASR Voice Recorder connection test or completed upload."""
    try:
        # ASR sends its token inside the multipart body, so Flask must parse
        # the request before authentication can complete. Apply the regular
        # audio-file ceiling to this route before parsing instead of the
        # larger global video ceiling. The small allowance covers multipart
        # headers and metadata around a file at the configured limit.
        from src.models import SystemSetting
        regular_limit_mb = max(1, int(SystemSetting.get_setting('max_file_size_mb', 250)))
        # Assigning request.max_content_length requires Flask >= 3.1 /
        # Werkzeug >= 3.1 (older versions expose it as a read-only property
        # and this line raises AttributeError, 500ing every upload).
        # requirements.txt pins flask==3.1.0 / werkzeug==3.1.3.
        request.max_content_length = regular_limit_mb * 1024 * 1024 + 64 * 1024

        secret = request.form.get('secret', '')
        owner = load_user_from_token_value(secret)
        if owner is None:
            return jsonify(api_error('authentication_failed')), 401
        # A scoped token must carry 'upload' (mailr spec G1); full tokens pass.
        _token = request.environ.get('_speakr_secret_token')
        if _token is not None and _token.scope_set is not None and 'upload' not in _token.scope_set:
            return jsonify(api_error('authentication_failed')), 401

        uploaded_file = request.files.get('file')
        if uploaded_file is None:
            upload_fields = ('file_name', 'date', 'duration', 'note')
            has_upload_metadata = any(request.form.get(field) for field in upload_fields)
            if not has_upload_metadata:
                return jsonify({'status': 'ok', 'connection_test': True}), 200
            return jsonify(api_error('no_file_provided')), 400

        form = {}
        note = request.form.get('note')
        if note is not None:
            form['notes'] = note
        meeting_date = _asr_meeting_date(request.form.get('date'))
        if meeting_date:
            form['meeting_date'] = meeting_date
        # The same bytes are a new recording when the kept span differs.
        # Absent fields stay absent so an empty string still means no cut.
        for name in ('trim_start', 'trim_end'):
            if request.form.get(name) is not None:
                form[name] = request.form.get(name)

        return ingest_uploaded_recording(
            owner=owner,
            uploaded_file=uploaded_file,
            form=form,
            original_filename=_normalize_asr_filename(
                request.form.get('file_name'),
                uploaded_file,
            ),
            processing_source='asr_voice_recorder',
            success_status=200,
            reuse_duplicate=True,
        )
    except RequestEntityTooLarge:
        return jsonify(api_error('file_too_large')), 413


@api_v1_bp.route('/recordings/upload', methods=['POST'])
@require_scope('upload')
@login_required
def upload_recording():
    """
    Upload a recording and queue transcription (API).

    Multipart form-data fields:
      - file (required)
      - notes (optional)
      - title (optional)
      - meeting_date (optional, ISO 8601 date or datetime; a date alone is
        stored as noon UTC; another value is refused with 400
        invalid_meeting_date)
      - file_last_modified (optional, ms epoch)
      - language (optional)
      - min_speakers (optional)
      - max_speakers (optional)
      - hotwords (optional)
      - initial_prompt (optional)
      - transcription_model (optional, validated against admin-curated list)
      - prompt_variables (optional, JSON object of `{variable_name: value}`
        substituted into `{{name}}` placeholders in the resolved summary
        prompt at summarisation time)
      - folder_id (optional)
      - tag_ids[0], tag_ids[1], ... (optional)
      - tag_id (optional, legacy)
      - participants (optional, comma-separated, at most 500 characters)
      - external_refs (optional, JSON array of references)
      - idempotency_key (optional, 1 to 100 characters)
      - strict (optional, true: a tag or folder you cannot use is an error)
      - allow_duplicate (optional, used only while the System Setting
        replay_duplicate_uploads is on; true: store a new copy with a
        duplicate_warning where the earlier recording of the same bytes and
        kept span would be returned with duplicate_replay and duplicate_of)
      - trim_start (optional, whole seconds): keep from this second through
        the real end. An empty string is the same as omitting it.
      - trim_end (optional, whole seconds): keep from the start through this
        second. An empty string is the same as omitting it. A value at or
        beyond the probed duration keeps through the real end.
    """
    from src.api.recordings import ingest_uploaded_recording
    from src.models import Folder, Tag
    from src.services import external_refs as xr
    form = request.form

    # A meeting date the upload cannot store is refused before the file is
    # read, as on the PATCH; the web upload falls back to the file's date.
    try:
        parse_meeting_date(form.get('meeting_date'))
    except MeetingDateError:
        return jsonify(api_error('invalid_meeting_date')), 400
    participants = form.get('participants')
    if participants is not None and len(participants) > PARTICIPANTS_MAX_CHARS:
        return jsonify({'error': translate('server.apiError.participants_too_long'), 'code': 'invalid_parameter'}), 400
    clean_refs = []
    if form.get('external_refs'):
        try:
            clean_refs = xr.validate_list(json.loads(form['external_refs']))
        except ValueError as e:
            code = getattr(e, 'code', 'invalid_parameter')
            status = getattr(e, 'status', 400)
            return jsonify({'error': str(e) if isinstance(e, xr.RefError)
                            else translate('server.apiError.external_refs_not_json'),
                            'code': code}), status
    key = (form.get('idempotency_key') or '').strip() or None
    if key is not None and len(key) > 100:
        return jsonify({'error': translate('server.apiError.invalid_idempotency_key'), 'code': 'invalid_parameter'}), 400
    cutoff = datetime.utcnow() - timedelta(hours=24)

    def _replay():
        earlier = (Recording.query
                   .filter(owned_condition(current_user), Recording.upload_idempotency_key == key,
                           Recording.created_at >= cutoff)
                   .order_by(Recording.id.desc()).first())
        if earlier is None:
            return None
        data = earlier.to_dict(viewer_user=current_user)
        data['external_refs'] = [r.to_dict() for r in xr.refs_for(earlier.id, current_user.id)]
        data['idempotent_replay'] = True
        return jsonify(data), 200

    if key:
        replay = _replay()
        if replay is not None:
            return replay
        # The key is unique per user (#476): one older than 24 hours is
        # cleared so this upload can take it.
        Recording.query.filter(owned_condition(current_user), Recording.upload_idempotency_key == key,
                               Recording.created_at < cutoff).update({'upload_idempotency_key': None},
                                                                     synchronize_session=False)
        db.session.commit()

    # Report tags and folders the upload cannot use (the pipeline drops them).
    asked_tags = [form.get(f'tag_ids[{i}]') for i in range(100) if form.get(f'tag_ids[{i}]')] \
        or ([form.get('tag_id')] if form.get('tag_id') else [])
    from src.services.tag_apply import share_scope_refusal, tag_use_error
    ignored_tags, usable_tags = [], []
    for raw in asked_tags:
        tag = db.session.get(Tag, int(raw)) if str(raw).isdigit() else None
        if tag_use_error(current_user.id, tag):
            ignored_tags.append(int(raw) if str(raw).isdigit() else raw)
        else:
            usable_tags.append(tag)
    ignored_folder = None
    upload_folder = None
    if form.get('folder_id'):
        from src.services.folder_assign import folder_share_refusal, placement_error
        raw = form.get('folder_id')
        folder = db.session.get(Folder, int(raw)) if str(raw).isdigit() else None
        if folder is None or placement_error(current_user.id, folder, current_user, 'ignored'):
            ignored_folder = int(raw) if str(raw).isdigit() else raw
        else:
            upload_folder = folder
    if (form.get('strict') or '').lower() == 'true' and (ignored_tags or ignored_folder is not None):
        return jsonify({'error': translate('server.apiError.upload_tag_or_folder_forbidden'),
                        'code': 'invalid_parameter',
                        'ignored': {'tag_ids': ignored_tags, 'folder_id': ignored_folder}}), 400
    if upload_folder is not None:
        # Uploading into a group folder shares the recording: a scoped token
        # needs the share scope, as a move into the folder does.
        refusal = folder_share_refusal(upload_folder, current_user.id)
        if refusal is not None:
            return refusal
    # A tag that would share the recording when processing completes needs
    # the share scope, as on POST /recordings/{id}/tags; nothing is stored
    tag_refusal = share_scope_refusal(usable_tags, owner_id=current_user.id)
    if tag_refusal is not None:
        return tag_refusal

    def _prepare(recording):
        if participants is not None:
            recording.participants = clean_participants(participants.strip()) or None
        if key:
            recording.upload_idempotency_key = key
        db.session.flush()
        for clean in clean_refs:
            xr.add(recording, current_user.id, clean)

    response = ingest_uploaded_recording(owner=current_user, uploaded_file=request.files.get('file'),
                                         form=form, prepare=_prepare, on_conflict=_replay if key else None)
    body, status = (response if isinstance(response, tuple) else (response, response.status_code))
    if status in (200, 201, 202):
        data = body.get_json() or {}
        if data.get('id'):
            data['external_refs'] = [r.to_dict() for r in xr.refs_for(data['id'], current_user.id)]
        if not data.get('duplicate_replay'):
            data['ignored'] = {'tag_ids': ignored_tags, 'folder_id': ignored_folder}
        # A duplicate replay returned an earlier recording as it is: its
        # `ignored` (set by the pipeline) names every tag, the folder and the
        # fields this upload sent, none of which was stored.
        return jsonify(data), status
    return response


from src.api.api_v1_parity import register_parity_routes as _register_parity_routes
_register_parity_routes(api_v1_bp, require_scope, rate_limit, public_route, OPENAPI_SPEC)
