"""The OpenAPI document served at ``/api/v1/openapi.json``.

The document is separate from the routes in ``src/api/api_v1.py``, so it can
be read without importing the blueprint. The paths of
``src/api/api_v1_parity.py`` are added once, when ``api_v1`` is imported. The
statuses and limits are imported from the modules that define them.
"""

from src.models.recording_status import RECORDING_STATUSES
from src.services.recording_deletion import MAX_BATCH_DELETE
from src.services.reprocessing import MAX_BATCH_REPROCESS
from src.utils.assistant_limits import MAX_QUESTION_CHARS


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
                               "reads here whether it can exchange a user's access token, and whether the "
                               "exchange creates the account of a person who has none "
                               "(sso_exchange_provisioning). exchange_client_allowed is null unless client_id "
                               "is given; it is true only when that client ID is in both "
                               "sso_api_allowed_clients and sso_api_exchange_clients. Rate-limited per IP "
                               "address.",
                "security": [],
                "parameters": [
                    {"name": "client_id", "in": "query", "required": False, "schema": {"type": "string"}}
                ],
                "responses": {"200": {"description": "SSO status",
                                      "content": {"application/json": {"schema": {
                                          "type": "object",
                                          "properties": {
                                              "sso_token_exchange": {"type": "boolean"},
                                              "sso_exchange_provisioning": {"type": "boolean"},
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
        "/live-text": {
            "get": {
                "tags": ["Live text"],
                "summary": "List your running recordings with live text",
                "description": "Empty while the enable_live_text setting is off or nothing is being recorded.",
                "responses": {"200": {"description": "live_texts: id and started_at of each, newest first"}}
            }
        },
        "/live-text/{live_id}": {
            "get": {
                "tags": ["Live text"],
                "summary": "Read the live text of a running recording",
                "description": "Draft text. Speaker labels are provisional and are null when the service returns no voice embeddings. Pass next_since of the last answer as since to get only what is new. The text is removed when the recording is uploaded or discarded, and at the latest a day after the recording ends. The full transcript is then on the recording.",
                "parameters": [
                    {"name": "live_id", "in": "path", "required": True, "schema": {"type": "string"}},
                    {"name": "since", "in": "query", "schema": {"type": "integer", "default": 0, "minimum": 0}}
                ],
                "responses": {
                    "200": {"description": "segments (id, start_time, end_time, speaker, text), speakers (label to name, for saved voice profiles), next_since, has_more, ended"},
                    "400": {"description": "invalid_parameter"},
                    "404": {"description": "live_text_not_found"}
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
            "post": {"tags": ["Chat"], "summary": "Chat about recording", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "requestBody": {"content": {"application/json": {"schema": {"type": "object", "required": ["message"], "properties": {"message": {"type": "string", "maxLength": MAX_QUESTION_CHARS}, "conversation_history": {"type": "array", "description": "Earlier messages, oldest first. The newest 40 (at most 60,000 characters of content together) reach the model; older ones are left out.", "items": {"type": "object", "required": ["role", "content"], "properties": {"role": {"type": "string", "enum": ["user", "assistant"]}, "content": {"type": "string"}}}}}}}}}, "responses": {"200": {"description": "Chat response"}, "403": {"description": "The monthly token budget of the user is used up (code token_budget_exceeded)"}}}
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
                                    "folder_name": {"type": "string", "description": "Name of one of your own folders, instead of its id. A group folder is given by its id. Not used when folder_id is sent. The name is matched as in tag_names. A name without exactly one matching folder is listed in ignored.folder_name, and the default folder of the token is used if there is one. Folders are not created."},
                                    "tag_id": {"type": "integer"},
                                    "tag_ids[0]": {"type": "integer"},
                                    "tag_ids[1]": {"type": "integer"},
                                    "tag_names[0]": {"type": "string", "description": "Name of one of your own tags, instead of its id. A group tag is given by its id. Upper and lower case are treated as equal when no tag has the exact spelling. A name without exactly one matching tag is listed in ignored.tag_names. Tags are not created."},
                                    "tag_names[1]": {"type": "string"},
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
            "put": {"tags": ["Tags"], "summary": "Update tag", "description": "After a change of group_id, auto_share_on_apply or share_with_group_lead, the recordings that carry the tag are shared as the new values say, as in the web app. A change that creates shares requires the share scope.", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {"name": {"type": "string"}, "color": {"type": "string"}, "custom_prompt": {"type": "string"}, "title_prompt": {"type": "string"}, "group_id": {"type": "integer", "nullable": True, "description": "Group of the tag; null for a personal tag. Only the creator of a group tag can make it personal. Only an admin of the new group can set it. On another user's recording, a change to a group needs edit access and re-share permission."}, "auto_share_on_apply": {"type": "boolean", "description": "Group tags only: share the tagged recordings with every group member"}, "share_with_group_lead": {"type": "boolean", "description": "Group tags only: share the tagged recordings with the group admins"}, "default_language": {"type": "string"}, "default_min_speakers": {"type": "integer"}, "default_max_speakers": {"type": "integer"}, "default_hotwords": {"type": "string"}, "default_initial_prompt": {"type": "string"}, "default_transcription_model": {"type": "string"}, "retention_days": {"type": "integer", "nullable": True}, "protect_from_deletion": {"type": "boolean"}, "is_auto_process": {"type": "boolean"}}}}}}, "responses": {"200": {"description": "Tag updated"}, "403": {"description": "Not an admin of the new group, a recording that does not allow the group tag, or a token without the share scope for a change that creates shares"}}},
            "delete": {"tags": ["Tags"], "summary": "Delete tag", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "responses": {"200": {"description": "Tag deleted"}}}
        },
        "/folders": {
            "get": {"tags": ["Folders"], "summary": "List folders", "responses": {"200": {"description": "Array of folders the user can access", "content": {"application/json": {"schema": {"type": "array", "items": {"$ref": "#/components/schemas/Folder"}}}}}}},
            "post": {"tags": ["Folders"], "summary": "Create folder", "requestBody": {"content": {"application/json": {"schema": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}, "color": {"type": "string"}, "group_id": {"type": "integer", "nullable": True}, "parent_id": {"type": "integer", "nullable": True}, "custom_prompt": {"type": "string"}, "title_prompt": {"type": "string"}, "default_language": {"type": "string"}, "default_min_speakers": {"type": "integer"}, "default_max_speakers": {"type": "integer"}, "default_hotwords": {"type": "string"}, "default_initial_prompt": {"type": "string"}, "default_transcription_model": {"type": "string"}, "retention_days": {"type": "integer"}}}}}}, "responses": {"201": {"description": "Folder created"}}}
        },
        "/folders/{id}": {
            "get": {"tags": ["Folders"], "summary": "Get folder", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "responses": {"200": {"description": "Folder", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Folder"}}}}}},
            "patch": {"tags": ["Folders"], "summary": "Update folder", "description": "Also accepted as PUT. After a change of group_id, auto_share_on_apply or share_with_group_lead, the recordings in the folder are shared as the new values say, as in the web app. A change that creates shares requires the share scope.", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}], "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {"name": {"type": "string"}, "color": {"type": "string"}, "parent_id": {"type": "integer", "nullable": True}, "group_id": {"type": "integer", "nullable": True, "description": "Group of the folder; null for a personal folder. Only the creator of a group folder can make it personal. Only an admin of the new group can set it; a folder with subfolders keeps its group. On another user's recording, a change to a group needs edit access and re-share permission."}, "auto_share_on_apply": {"type": "boolean", "description": "Group folders only: share the recordings in the folder with every group member"}, "share_with_group_lead": {"type": "boolean", "description": "Group folders only: share the recordings in the folder with the group admins"}, "custom_prompt": {"type": "string"}, "title_prompt": {"type": "string"}, "default_language": {"type": "string"}, "default_min_speakers": {"type": "integer"}, "default_max_speakers": {"type": "integer"}, "default_hotwords": {"type": "string"}, "default_initial_prompt": {"type": "string"}, "default_transcription_model": {"type": "string"}, "retention_days": {"type": "integer"}}}}}}, "responses": {"200": {"description": "Folder updated"}}},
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
        {"name": "Live text", "description": "Draft text of recordings that are running"},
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
