"""Hot System Settings: the one owner.

A hot setting is a System Setting that an administrator can change while
Speakr runs and that falls back to an environment variable. Each one is
declared once, in SETTINGS below: its key, its .env variable, its type, its
default, whether the admin page may edit it, whether its value is secret, and
the modules that read it at run time (its consumers). Every reader and writer
goes through this module:

- get(key): the value in effect. A saved value wins; while none is saved (or
  the saved one cannot be read as the declared type), the .env value applies,
  and without one the default.
- module_attributes(__name__, 'NAME', ...): module attributes that call get()
  on every read, for the modules that read a setting as ``_self.NAME``.
- clean(key, raw) and save(key, text): the admin save path. An empty value
  clears the saved value, so .env applies again (#567).
- display_value(key), source(key), admin_listed(key), managed_error(key):
  what the admin settings list and the save route show and refuse.
- seed_rows(): the rows that the first start creates, with no value.

Parsing, one rule per source:
- a boolean, from either source: parse_bool. true, 1 or yes in any case is
  on; any other value is off. A blank .env value is off, not unset, so
  ALLOW_REGISTRATION= keeps registration closed (#479).
- .env: unset means not set. For the other types a blank value, an integer
  or a number that cannot be read, or a value outside the declared choices
  means not set.
- saved: blank means not set (the admin save clears with an empty value and
  stores "true" or "false" for a switch). An integer or number that cannot be
  read, or a value outside the declared choices, means not set.
- allowed_attachment_extensions, from either source, is the one exception: a
  list with an entry that is not an extension is not "not set" (which would
  allow every extension). get() returns its text as written and new uploads
  are refused until it is corrected (interpret_attachment_extensions). The
  admin save refuses such a list, so it comes from .env, and
  warn_unreadable_env() names the entries in the log at startup.

tests/test_system_settings_owner.py fails when another module reads one of
these .env variables, keeps its own map of keys, variables or defaults, or
reads a hot setting from the SystemSetting table directly.

The pure declaration shape and parsing helpers live in
src/config/settings_spec.py and are re-exported here.
"""

import os
import sys
from types import MappingProxyType, ModuleType
from typing import Any, Callable, Optional, Tuple

from src.config.settings_spec import (
    BOOLEAN,
    FALSE_WORDS,
    FLOAT,
    INTEGER,
    STRING,
    TRUE_WORDS,
    TYPES,  # noqa: F401  (re-export)
    AttachmentExtensionList,  # noqa: F401  (re-export)
    HotSetting,
    SettingValueError,
    _integer,
    _shown_entries,
    as_text,
    interpret_attachment_extensions,
    parse_bool,  # noqa: F401  (re-export)
    parse_env,
    parse_saved,
)

SETTINGS = (
    HotSetting('allow_registration', 'ALLOW_REGISTRATION', BOOLEAN, True,
               'Whether self-service registration is open.',
               consumers=('src.api.api_v1_parity', 'src.api.auth')),
    HotSetting('registration_allowed_domains', 'REGISTRATION_ALLOWED_DOMAINS', STRING, '',
               'Comma/whitespace-separated domains allowed to register. Empty means no restriction.',
               consumers=('src.api.auth',)),
    HotSetting('registration_requires_approval', 'REGISTRATION_REQUIRES_APPROVAL', BOOLEAN, False,
               'Whether administrator approval is required before a new account can be used.',
               consumers=('src.services.account_approval',)),
    HotSetting('users_can_delete', 'USERS_CAN_DELETE', BOOLEAN, True,
               'Whether non-admin users can delete their recordings.',
               consumers=('src.services.recording_deletion',)),
    HotSetting('enable_public_sharing', 'ENABLE_PUBLIC_SHARING', BOOLEAN, True,
               'Whether public share links are allowed.',
               consumers=('src.api.shares', 'src.app', 'src.services.public_shares')),
    HotSetting('enable_version_history', 'ENABLE_VERSION_HISTORY', BOOLEAN, False,
               'Keep the earlier versions of transcripts, summaries and notes, so that the owner of a recording can compare and restore them. Each user can turn the version history off for their own recordings. Off by default.',
               consumers=('src.services.version_history',)),
    HotSetting('version_history_days', 'VERSION_HISTORY_DAYS', INTEGER, 90,
               'Days after which an earlier version is removed. With 0, versions are kept without a time limit.',
               consumers=('src.api.auth', 'src.services.version_history')),
    HotSetting('version_history_max_versions', 'VERSION_HISTORY_MAX_VERSIONS', INTEGER, 20,
               'Earlier versions kept of each transcript, summary and notes. The oldest are removed first.',
               positive=True, consumers=('src.services.version_history',)),
    HotSetting('version_history_max_kb', 'VERSION_HISTORY_MAX_KB', INTEGER, 1024,
               'Space for the earlier versions of one recording, in KB of the database. The oldest are removed first.',
               positive=True, consumers=('src.services.version_history',)),
    HotSetting('enable_persistent_chats', 'ENABLE_PERSISTENT_CHATS', BOOLEAN, False,
               'Keep Ambrose chats with recordings and on Ask Ambrose, so that users can return to them. Each user can turn chat history off for their own account. Off by default.',
               exposed=False, consumers=('src.services.ambrose_chats',)),
    HotSetting('chat_history_days', 'CHAT_HISTORY_DAYS', INTEGER, 90,
               'Days after which a saved Ambrose chat is removed. With 0, chats are kept without a time limit.',
               non_negative=True, exposed=False, consumers=('src.services.ambrose_chats',)),
    HotSetting('chat_lost_access', 'CHAT_LOST_ACCESS', STRING, 'keep',
               choices=('keep', 'answers', 'following', 'chat'), choice_error=('invalid_chat_lost_access', 'choices'),
               description=(
               'What happens to saved Ambrose chats when a user loses access to a recording of another person: keep the chats, delete the answers that used the recording, delete everything from the first such answer on (following), or delete the whole chat. A stricter choice also applies to access lost earlier.'),
               exposed=False, consumers=('src.services.ambrose_chat_access',)),
    HotSetting('max_chats_per_recording', 'MAX_CHATS_PER_RECORDING', INTEGER, 20,
               'Saved Ambrose chats kept for one recording and user. With 0, there is no limit.',
               non_negative=True, exposed=False, consumers=('src.services.ambrose_chats',)),
    HotSetting('max_ask_chats_per_user', 'MAX_ASK_CHATS_PER_USER', INTEGER, 50,
               'Saved Ask Ambrose chats kept per user. With 0, there is no limit.',
               non_negative=True, exposed=False, consumers=('src.services.ambrose_chats',)),
    HotSetting('enable_attachments', 'ENABLE_ATTACHMENTS', BOOLEAN, False,
               'Allow recording owners to attach files and viewers to download them. Off by default.',
               exposed=True, consumers=('src.api.api_v1', 'src.api.attachments', 'src.api.auth', 'src.api.recordings',
                                        'src.api.system', 'src.models.recording', 'src.services.public_shares',
                                        'src.services.recording_list')),
    HotSetting('allow_public_attachments', 'ALLOW_PUBLIC_ATTACHMENTS', BOOLEAN, True,
               'Allow owners to include attachments in public links. Each link must opt in.',
               consumers=('src.services.public_shares',)),
    HotSetting('max_attachment_size_mb', 'MAX_ATTACHMENT_SIZE_MB', INTEGER, 10,
               'Maximum size of each new attachment in MB.',
               positive=True, exposed=True, consumers=('src.api.attachments', 'src.api.system')),
    HotSetting('max_attachments_per_recording', 'MAX_ATTACHMENTS_PER_RECORDING', INTEGER, 20,
               'Maximum number of files attached to one recording.',
               positive=True, exposed=True,
               consumers=('src.api.attachments', 'src.api.system', 'src.services.recording_merge')),
    HotSetting('allowed_attachment_extensions', 'ALLOWED_ATTACHMENT_EXTENSIONS', STRING, '',
               'Extensions an owner may attach, separated by commas, spaces or semicolons, '
               'such as doc, docx, txt. '
               'Empty allows every extension. A file is judged by its final extension, ignoring case. '
               'Files already attached are kept when the list changes.',
               exposed=True, consumers=('src.api.attachments', 'src.api.system')),
    HotSetting('enable_internal_sharing', 'ENABLE_INTERNAL_SHARING', BOOLEAN, False,
               'Whether internal sharing between users and groups is allowed.',
               exposed=True,
               consumers=(
                   'src.api.admin',
                   'src.api.api_v1',
                   'src.api.auth',
                   'src.api.events',
                   'src.api.folders',
                   'src.api.groups',
                   'src.api.inquire',
                   'src.api.recordings',
                   'src.api.shares',
                   'src.api.speakers',
                   'src.api.system',
                   'src.api.tags',
                   'src.api.templates',
                   'src.app',
                   'src.services.embeddings',
                   'src.tasks.processing',
               )),
    HotSetting('show_usernames_in_ui', 'SHOW_USERNAMES_IN_UI', BOOLEAN, False,
               'Whether usernames are visible in the UI.',
               exposed=True,
               consumers=(
                   'src.api.recordings',
                   'src.api.shares',
                   'src.api.system',
                   'src.app',
                   'src.models.sharing',
                   'src.services.recording_scope',
                   'src.services.user_lookup',
               )),
    HotSetting('user_search_scope', 'USER_SEARCH_SCOPE', STRING, '',
               choices=('everyone', 'groups', 'exact'), choice_error=('invalid_user_search_scope', 'scopes'),
               description=(
               'Who a user can find by part of a username when sharing: everyone, groups or exact. Unset: everyone when usernames are shown, else exact.'),
               exposed=True,
               consumers=('src.api.system', 'src.services.user_lookup')),
    HotSetting('disable_browser_recording', 'DISABLE_BROWSER_RECORDING', BOOLEAN, False,
               'Whether recording in the browser is disabled. The Record tab is hidden, the microphone and screen capture are blocked in the browser, and new recorder sessions are refused. Uploads and meeting bots are unaffected.',
               consumers=('src.services.live_text', 'src.api.recording_sessions', 'src.api.recordings', 'src.app',
                          'src.services.recording_ingestion')),
    HotSetting('replay_duplicate_uploads', 'REPLAY_DUPLICATE_UPLOADS', BOOLEAN, False,
               'Whether an upload of a file the same user already has is answered with the existing recording. Off: the file is stored again as a new recording, marked as a duplicate. Files from the watch folder and meeting bot recordings are always stored.',
               consumers=('src.services.recording_ingestion',)),
    HotSetting('enable_incognito_mode', 'ENABLE_INCOGNITO_MODE', BOOLEAN, False,
               'Whether incognito recording is enabled.',
               exposed=True,
               consumers=('src.api.recordings', 'src.api.system')),
    HotSetting('incognito_temp_max_age_hours', 'INCOGNITO_TEMP_MAX_AGE_HOURS', INTEGER, 6,
               'Hours after which a leftover temporary file of an incognito request is removed. Longer than the longest incognito request.',
               consumers=('src.services.incognito_temp',)),
    HotSetting('incognito_mode_default', 'INCOGNITO_MODE_DEFAULT', BOOLEAN, False,
               'Default incognito state for new recordings.',
               exposed=True,
               consumers=('src.api.system',)),
    HotSetting('enable_auto_deletion', 'ENABLE_AUTO_DELETION', BOOLEAN, False,
               'Master switch for automatic deletion of old recordings.',
               consumers=(
                   'src.api.admin',
                   'src.api.auth',
                   'src.api.events',
                   'src.api.folders',
                   'src.api.groups',
                   'src.api.inquire',
                   'src.api.recordings',
                   'src.api.speakers',
                   'src.api.system',
                   'src.api.tags',
                   'src.api.templates',
                   'src.app',
                   'src.config.startup',
                   'src.services.retention',
               )),
    HotSetting('global_retention_days', 'GLOBAL_RETENTION_DAYS', INTEGER, 0,
               'Number of days to retain recordings globally. 0 disables auto-deletion.',
               consumers=('src.api.admin', 'src.app', 'src.config.startup', 'src.services.retention')),
    HotSetting('deletion_mode', 'DELETION_MODE', STRING, 'full_recording',
               choices=('audio_only', 'full_recording'), choice_error=('invalid_deletion_mode_value', None),
               description=(
               'Deletion mode: audio_only or full_recording.'),
               consumers=(
                   'src.api.admin',
                   'src.api.recordings',
                   'src.api.system',
                   'src.app',
                   'src.services.retention',
               )),
    HotSetting('recording_tombstone_days', 'RECORDING_TOMBSTONE_DAYS', INTEGER, 90,
               'Days to keep changes-feed tombstones.',
               consumers=('src.services.recording_changes',)),
    HotSetting('job_failed_retention_hours', 'JOB_FAILED_RETENTION_HOURS', INTEGER, 168,
               'Hours a failed processing job is kept for the job lists after it ended, so that an administrator can still look into it. Completed jobs are kept for 7 days. 0 keeps failed jobs until they are cleared.',
               consumers=('src.services.job_queue',)),
    HotSetting('webhook_delivery_retention_days', 'WEBHOOK_DELIVERY_RETENTION_DAYS', INTEGER, 30,
               'Days to keep webhook delivery records (with their payloads) after they were created. 0 keeps them without limit.',
               consumers=('src.services.webhook_dispatch',)),
    HotSetting('webhook_omit_titles', 'WEBHOOK_OMIT_TITLES', BOOLEAN, False,
               'Whether the recording title and the original filename are left out of webhook payloads.',
               consumers=('src.services.webhook_dispatch',)),
    HotSetting('auto_export_delete_with_recording', 'AUTO_EXPORT_DELETE_WITH_RECORDING', BOOLEAN, False,
               'Whether the automatically exported file of a recording is deleted with the recording. Off: the file is renamed with the [deleted]_ prefix and its content is kept.',
               consumers=('src.file_exporter',)),
    HotSetting('video_retention', 'VIDEO_RETENTION', BOOLEAN, False,
               'Whether to keep the original video stream.',
               exposed=True,
               consumers=(
                   'src.api.system',
                   'src.app',
                   'src.services.recording_ingestion',
                   'src.tasks.processing',
               )),
    HotSetting('video_passthrough_asr', 'VIDEO_PASSTHROUGH_ASR', BOOLEAN, False,
               'Whether to send original video to ASR.',
               consumers=(
                   'src.services.recording_ingestion',
                   'src.tasks.processing',
               )),
    HotSetting('asr_async_jobs', 'ASR_ASYNC_JOBS', BOOLEAN, True,
               'Whether the asynchronous jobs API of the WhisperX ASR service is used when the service advertises it. Off: every transcription is sent to the synchronous /asr endpoint.',
               consumers=('src.services.transcription.connectors.asr_endpoint',)),
    HotSetting('enable_live_text', 'ENABLE_LIVE_TEXT', BOOLEAN, False,
               'Show a draft of the spoken text while a recording is made in the browser. The recording is transcribed in short pieces, and once more in full after the upload, so the use of the transcription service is about doubled.',
               exposed=True,
               consumers=('src.api.system', 'src.services.live_text')),
    HotSetting('live_text_as_transcript', 'LIVE_TEXT_AS_TRANSCRIPT', BOOLEAN, False,
               'Use the live text as the transcript of a recording made in the browser, without a second transcription of the recording. Only parts without live text are transcribed after the upload. When speaker labels are on, version 0.7.1 or later of the WhisperX ASR service is required. With any other service, recordings with speaker labels are transcribed in full.',
               consumers=('src.services.live_transcript',)),
    HotSetting('match_speakers_across_chunks', 'MATCH_SPEAKERS_ACROSS_CHUNKS', BOOLEAN, True,
               'Whether a speaker of a recording that is transcribed in chunks keeps the label of an earlier chunk when the voice embeddings returned by the transcription service match. Turn this off to number the speakers of each chunk separately.',
               consumers=('src.tasks.processing',)),
    HotSetting('transcript_corrections', 'TRANSCRIPT_CORRECTIONS', BOOLEAN, True,
               'Whether the automatic transcript corrections of an account are applied to its new and retranscribed recordings and can be edited on the account page. Off: the saved rules are kept and not applied.',
               consumers=('src.api.auth', 'src.tasks.processing')),
    HotSetting('local_speaker_embeddings', 'LOCAL_SPEAKER_EMBEDDINGS', BOOLEAN, False,
               'Whether voice embeddings are computed on this server for recordings whose transcription service returns speaker labels without embeddings. Off by default: a voice embedding is biometric data, and the setting applies to the recordings of all users. The published images include the speaker model.',
               consumers=('src.services.local_voice_embeddings',)),
    HotSetting('help_center_url', 'HELP_CENTER_URL', STRING, '',
               'Optional help center URL.',
               consumers=('src.app',)),
    HotSetting('help_center_label', 'HELP_CENTER_LABEL', STRING, '',
               'Optional help center label.',
               consumers=('src.app',)),
    HotSetting('default_ui_theme', 'DEFAULT_UI_THEME', STRING, 'cards',
               'UI theme for new accounts, and for the sign-in pages in a browser with no saved theme.',
               consumers=('src.config.ui_themes', 'src.services.user_defaults')),
    HotSetting('default_color_scheme', 'DEFAULT_COLOR_SCHEME', STRING, 'emerald',
               'Color scheme for new accounts, and for the sign-in pages in a browser with no saved color scheme.',
               consumers=('src.config.ui_themes', 'src.services.user_defaults')),
    HotSetting('default_audio_player_position', 'DEFAULT_AUDIO_PLAYER_POSITION', STRING, 'top',
               'Audio player position on the recording page for new accounts: top or bottom.',
               consumers=('src.config.ui_themes', 'src.services.user_defaults')),
    HotSetting('default_ui_language', 'DEFAULT_UI_LANGUAGE', STRING, 'en',
               'Interface language for new accounts: the code of a shipped language, such as en or de.',
               consumers=('src.services.user_defaults',)),
    HotSetting('default_transcription_language', 'DEFAULT_TRANSCRIPTION_LANGUAGE', STRING, 'auto',
               'Transcription language for new accounts: auto (the service detects it) or a language code such as en.',
               consumers=('src.services.user_defaults',)),
    HotSetting('default_output_language', 'DEFAULT_OUTPUT_LANGUAGE', STRING, 'auto',
               'Language of summaries, chat and translations for new accounts: auto (the model decides) or an English language name such as German.',
               consumers=('src.services.user_defaults',)),
    HotSetting('default_timezone_mode', 'DEFAULT_TIMEZONE_MODE', STRING, 'auto',
               'Time zone of new accounts: auto (the zone of the browser) or fixed (the default time zone).',
               consumers=('src.services.user_defaults',)),
    HotSetting('default_auto_summarization', 'DEFAULT_AUTO_SUMMARIZATION', BOOLEAN, True,
               'Whether new accounts have automatic summaries on.',
               consumers=('src.services.user_defaults',)),
    HotSetting('default_auto_speaker_labelling', 'DEFAULT_AUTO_SPEAKER_LABELLING', BOOLEAN, False,
               'Whether new accounts have automatic speaker labelling on.',
               consumers=('src.services.user_defaults',)),
    HotSetting('default_extract_events', 'DEFAULT_EXTRACT_EVENTS', BOOLEAN, False,
               'Whether new accounts have event extraction on.',
               consumers=('src.services.user_defaults',)),
    HotSetting('max_concurrent_uploads', 'MAX_CONCURRENT_UPLOADS', INTEGER, 3,
               'Maximum number of concurrent uploads.',
               exposed=True,
               consumers=('src.api.system',)),
    HotSetting('enable_email_verification', 'ENABLE_EMAIL_VERIFICATION', BOOLEAN, False,
               'Whether email verification is enabled.',
               consumers=('src.config.app_config', 'src.services.email')),
    HotSetting('require_email_verification', 'REQUIRE_EMAIL_VERIFICATION', BOOLEAN, False,
               'Whether verified email is required.',
               consumers=('src.config.app_config', 'src.services.email')),
    HotSetting('session_idle_timeout_minutes', 'SESSION_IDLE_TIMEOUT_MINUTES', INTEGER, 0,
               'Minutes without a request after which a browser session must sign in again. 0 means no idle timeout. API tokens are not affected.',
               consumers=('src.services.session_policy',)),
    HotSetting('sign_out_everywhere', 'SIGN_OUT_EVERYWHERE', STRING, 'default_on',
               choices=('default_off', 'default_on', 'always'),
               choice_error=('invalid_sign_out_everywhere', 'modes'),
               description=(
               'Whether signing out ends the sessions of the account in every browser: default_off (each user chooses, off until turned on), default_on (each user chooses, on until turned off) or always (on for every account). API tokens are not affected. Default: default_on.'),
               consumers=('src.api.auth', 'src.services.session_policy')),
    HotSetting('api_query_tokens_enabled', 'API_QUERY_TOKENS_ENABLED', BOOLEAN, False,
               'Whether an API token is accepted in the deprecated ?token= query parameter (GET and HEAD only). Off (the default): a token is accepted in a header only.',
               consumers=('src.utils.token_auth',)),
    HotSetting('sso_api_tokens_enabled', 'SSO_API_TOKENS_ENABLED', BOOLEAN, False,
               'Whether SSO access tokens from allowed apps are accepted on the API and can be exchanged for API tokens.',
               consumers=('src.auth.sso_access_tokens',)),
    HotSetting('sso_api_allowed_clients', 'SSO_API_ALLOWED_CLIENTS', STRING, '',
               'Comma-separated OIDC client IDs whose access tokens are accepted (matched against aud or azp). Empty means none.',
               consumers=('src.auth.sso_access_tokens',)),
    HotSetting('sso_api_exchange_clients', 'SSO_API_EXCHANGE_CLIENTS', STRING, '',
               'Comma-separated OIDC client IDs whose access tokens may be exchanged for API tokens. Each must also be in sso_api_allowed_clients. Empty means no exchange.',
               consumers=('src.auth.sso_access_tokens',)),
    HotSetting('sso_api_scopes', 'SSO_API_SCOPES', STRING, 'read',
               'Comma-separated scopes a request with an SSO access token has, and the most an exchanged token may have.',
               consumers=('src.auth.sso_access_tokens',)),
    HotSetting('sso_api_client_scopes', 'SSO_API_CLIENT_SCOPES', STRING, '',
               'Per-app scope limits, as client_id=scope1 scope2 pairs separated by commas or new lines. A listed app gets those scopes within sso_api_scopes; an app not listed gets sso_api_scopes.',
               consumers=('src.auth.sso_access_tokens',)),
    HotSetting('sso_api_subject_claim', 'SSO_API_SUBJECT_CLAIM', STRING, 'sub',
               'Claim of an SSO access token that names the user: sub (the default) or oid. With oid, a token whose sub matches no account is matched by its tid and oid claims, as stored at the last SSO sign-in to Speakr. Use oid for Microsoft Entra ID.',
               consumers=('src.auth.sso_access_tokens',)),
    HotSetting('sso_api_exchange_provisioning', 'SSO_API_EXCHANGE_PROVISIONING', BOOLEAN, False,
               'Whether the token exchange of an app in sso_api_exchange_clients creates the Speakr account of a person who has none, under the rules of a first SSO sign-in. SSO_AUTO_REGISTER must also be on. An existing account is never linked by email.',
               consumers=('src.auth.sso_access_tokens',)),
    HotSetting('sso_api_client_names', 'SSO_API_CLIENT_NAMES', STRING, '',
               'Display names for OIDC client IDs, as client_id=Name pairs separated by commas or new lines. Shown on API tokens created through the SSO token exchange.',
               consumers=('src.auth.sso_access_tokens',)),
    HotSetting('audit_log_enabled', 'AUDIT_LOG_ENABLED', BOOLEAN, True,
               'Whether sign-ins, access to recordings, changes, shares and administrative actions are recorded in the audit log. Changes of the audit log settings are recorded also when this is off.',
               consumers=('src.services.audit',)),
    HotSetting('audit_log_retention_days', 'AUDIT_LOG_RETENTION_DAYS', INTEGER, 365,
               'Days after which an audit log row is removed. 0 keeps the rows without limit.',
               consumers=('src.services.audit',)),
    HotSetting('audit_log_store_ip', 'AUDIT_LOG_STORE_IP', STRING, 'full',
               choices=('full', 'truncated', 'off'),
               description=(
               'How the client address is stored in the audit log: full, truncated (the /24 network of an IPv4 address, the /48 network of an IPv6 address) or off.'),
               consumers=('src.services.audit',)),
    HotSetting('audit_log_record_views', 'AUDIT_LOG_RECORD_VIEWS', BOOLEAN, True,
               'Whether opening and playing a recording in the web interface is recorded in the audit log. Downloads, exports, API reads and public link events are recorded in either case.',
               consumers=('src.services.audit',)),
    HotSetting('llm_request_timeout', 'LLM_REQUEST_TIMEOUT', INTEGER, 600,
               'Seconds to wait for a language model answer (the read timeout). Raise it for slow reasoning models.',
               consumers=('src.services.llm_config',)),
    HotSetting('llm_max_retries', 'LLM_MAX_RETRIES', INTEGER, 2,
               'How often a failed language model request is retried.',
               consumers=('src.services.llm_config',)),
    HotSetting('llm_connect_timeout', 'LLM_CONNECT_TIMEOUT', FLOAT, 30.0,
               'Seconds to wait for a connection to the language model server.',
               consumers=('src.services.llm_config',)),
    HotSetting('llm_write_timeout', 'LLM_WRITE_TIMEOUT', FLOAT, 30.0,
               'Seconds to wait while sending a request to the language model server.',
               consumers=('src.services.llm_config',)),
    HotSetting('enable_stream_options', 'ENABLE_STREAM_OPTIONS', BOOLEAN, True,
               'Whether streaming requests ask for token usage in the final chunk. Turn this off for servers that reject the OpenAI stream_options parameter.',
               consumers=('src.services.llm_config',)),
    HotSetting('fold_system_messages', 'FOLD_SYSTEM_MESSAGES', BOOLEAN, False,
               'Whether system messages after the first are sent as user messages that start with [System note], for every model. Turn this on for servers whose chat template accepts a system message only at the beginning. Without it, a request refused for this reason is repeated once in this form.',
               consumers=('src.services.llm_config',)),
    HotSetting('prefix_cache_optimized_prompts', 'PREFIX_CACHE_OPTIMIZED_PROMPTS', BOOLEAN, False,
               'Whether prompts are laid out so the provider can reuse the transcript prefix from its prompt cache.',
               consumers=('src.tasks.processing',)),
    HotSetting('text_model_cache_breakpoints', 'TEXT_MODEL_CACHE_BREAKPOINTS', BOOLEAN, False,
               'Whether the shared prompt prefix is sent as its own part with a cache breakpoint, for providers that need an explicit one. Used together with prompt cache optimization.',
               consumers=('src.tasks.processing',)),
    HotSetting('meeting_bot_max_minutes', 'MEETING_BOT_MAX_MINUTES', INTEGER, 180,
               'Minutes after which a meeting bot leaves the meeting. The audio recorded up to then is kept.',
               consumers=('src.services.meeting_bots.service',)),
    HotSetting('meeting_bot_max_concurrent', 'MEETING_BOT_MAX_CONCURRENT', INTEGER, 2,
               'Meeting bots that may be in meetings at the same time on this instance.',
               consumers=('src.services.meeting_bots.service', 'src.services.meeting_calendar.capacity')),
    HotSetting('meeting_bot_max_per_user', 'MEETING_BOT_MAX_PER_USER', INTEGER, 1,
               'Meeting bots that one user may have in meetings at the same time.',
               consumers=('src.services.meeting_bots.service', 'src.services.meeting_calendar.capacity')),
    HotSetting('meeting_bot_default_name', 'MEETING_BOT_DEFAULT_NAME', STRING, 'Speakr recorder',
               'Name a meeting bot joins with when the user set none. It must contain a word that marks it as a recorder.',
               consumers=('src.services.meeting_bots.service',)),
    HotSetting('meeting_bot_image', 'MEETING_BOT_IMAGE', BOOLEAN, True,
               'Whether a meeting bot shows the Speakr picture as its camera image, where the provider supports it.',
               consumers=('src.services.meeting_bots.service',)),
    HotSetting('meeting_bot_shared_recording', 'MEETING_BOT_SHARED_RECORDING', BOOLEAN, True,
               'Whether users who ask for a bot in the same meeting get one recording. The owner is the organizer of the meeting, or else the first user who asked, and the recording is shared with the others. Off, or while internal sharing is off: each of them gets a recording of their own, made from the audio of the one bot and transcribed separately.',
               consumers=('src.services.meeting_bots.delivery',)),
    HotSetting('firefox_direct_pages', 'FIREFOX_DIRECT_PAGES', BOOLEAN, False,
               'Whether Firefox loads the pages of Speakr itself while it is online. For a Speakr on a private address whose pages load incompletely in Firefox after a visit to a public page. The offline recorder is then not shown in Firefox when only the server cannot be reached.',
               consumers=('src.app',)),
    HotSetting('meeting_calendar_enabled', 'MEETING_CALENDAR_ENABLED', BOOLEAN, True,
               'Whether users who may send meeting bots can connect their Outlook calendar, so that a bot joins their meetings by itself. Needs the Microsoft app registration (MS_CALENDAR_*). Off: no calendar is read and no bot is sent from one.',
               consumers=('src.services.meeting_calendar.service',)),
    HotSetting('meeting_calendar_lead_seconds', 'MEETING_CALENDAR_LEAD_SECONDS', INTEGER, 60,
               'Seconds before the start of a calendar meeting at which its bot is sent (0 to 600).',
               consumers=('src.services.meeting_calendar.service',)),
    HotSetting('enable_voice_identify', 'ENABLE_VOICE_IDENTIFY', BOOLEAN, False,
               'Whether API clients may send voice embeddings and get the matching saved speaker (POST /api/v1/speakers/identify). Each account also needs the permission, and each token the voice scope. Voice profiles are never returned.',
               consumers=('src.services.voice_identify',)),
    HotSetting('asr_timeout_seconds', 'ASR_TIMEOUT', INTEGER, 1800,
               'Maximum time in seconds to wait for ASR transcription to complete. Without a saved value, ASR_TIMEOUT from .env applies, else the timeout of the ASR model, else 1800 seconds (30 minutes).',
               env_aliases=('asr_timeout_seconds',),
               consumers=(
                   'src.services.admin_jobs',
                   'src.services.transcription.base',
                   'src.services.transcription.registry',
                   'src.tasks.processing',
               )),
)

BY_KEY = MappingProxyType({s.key: s for s in SETTINGS})
BY_ATTRIBUTE = MappingProxyType({s.env: s for s in SETTINGS})

# System Settings rows that are not hot settings and that the generic admin
# settings routes neither list nor save: each has its own API. Both documents
# hold API keys, so they are also secret.
MANAGED_ELSEWHERE = MappingProxyType({
    'llm_config_json': 'llm_config_managed_elsewhere',
    'asr_config_json': 'asr_config_managed_elsewhere',
})
SECRET_KEYS = frozenset({s.key for s in SETTINGS if s.secret} | set(MANAGED_ELSEWHERE))

# The declaration in the tuple form (env var, default, type, description)
# that earlier code and the tests index. Derived from SETTINGS.
ENV_BACKED_SETTINGS = MappingProxyType(
    {s.key: (s.env, s.default, s.type, s.description) for s in SETTINGS})


def setting(key: str) -> HotSetting:
    """The declaration of a hot setting; KeyError for any other key."""
    return BY_KEY[key]


def is_hot(key) -> bool:
    return isinstance(key, str) and key in BY_KEY


def attachment_extensions_for_client():
    """The value GET /api/config sends: the normalized list, '' when every
    extension is allowed, None when the configured text cannot be read."""
    parsed = interpret_attachment_extensions(get('allowed_attachment_extensions'))
    return None if parsed.invalid else parsed.normalized


_warned_env_values = set()


def warn_unreadable_env(logger) -> bool:
    """Log a warning when ALLOWED_ATTACHMENT_EXTENSIONS has an entry that is
    not an extension. Called at startup (run_startup_tasks), so the mistake
    is in the container log; a request never logs it. A process logs each
    distinct value once. Returns True when the value is unreadable."""
    s = BY_KEY['allowed_attachment_extensions']
    found = False
    for name in (s.env,) + s.env_aliases:
        raw = os.environ.get(name)
        if raw is None:
            continue
        parsed = interpret_attachment_extensions(raw)
        if not parsed.invalid:
            continue
        found = True
        if (name, raw) in _warned_env_values:
            continue
        _warned_env_values.add((name, raw))
        entries = ', '.join(repr(entry) for entry in _shown_entries(parsed.invalid_tokens))
        if saved_value(s.key) is not None:
            effect = ('The list saved in System Settings applies. Without a saved list, '
                      'every new attachment is refused.')
        else:
            effect = 'Every new attachment is refused until the value is corrected.'
        logger.warning(
            '%s has invalid entries: %s. %s Each entry is 1 to 16 letters or digits; '
            'separate the entries with commas, spaces or semicolons.', name, entries, effect)
    return found


# --- Reading -----------------------------------------------------------------

_UNSET = object()


def env_value(key: str) -> Any:
    """The value from .env, else the default (no saved value is read)."""
    s = BY_KEY[key]
    for name in (s.env,) + s.env_aliases:
        value = parse_env(s, os.environ.get(name))
        if value is not None:
            return value
    return s.default


def _env_is_set(s: HotSetting) -> bool:
    return any(parse_env(s, os.environ.get(name)) is not None for name in (s.env,) + s.env_aliases)


def saved_value(key: str) -> Any:
    """The saved value as the declared type, or None when none applies.

    Read through SystemSetting.get_setting (and its per-request cache), so a
    saved change applies at the next read. Outside an app context nothing is
    saved."""
    s = BY_KEY[key]
    try:
        from flask import has_app_context
        if not has_app_context():
            return None
        from src.models import SystemSetting
        raw = SystemSetting.get_setting(key, _UNSET)
    except Exception:
        return None
    if raw is _UNSET:
        return None
    return parse_saved(s, raw)


def get(key: str) -> Any:
    """The value in effect: saved, else .env, else the default."""
    value = saved_value(key)
    return env_value(key) if value is None else value


def explicit(key: str) -> Any:
    """The saved or the .env value; None when neither is set, so the caller's
    own value (an ASR profile's timeout) applies."""
    value = saved_value(key)
    if value is not None:
        return value
    s = BY_KEY[key]
    return env_value(key) if _env_is_set(s) else None


def source(key: str) -> str:
    """Where get(key) takes its value from: 'setting', 'env' or 'default'."""
    if saved_value(key) is not None:
        return 'setting'
    return 'env' if _env_is_set(BY_KEY[key]) else 'default'


def display_value(key: str) -> str:
    """The value without a saved one (.env, else the default), as stored text."""
    return as_text(key, env_value(key))


def exposed_values() -> dict:
    """key -> value of every exposed setting, for GET /api/config. A secret
    setting is never exposed."""
    return {s.key: get(s.key) for s in SETTINGS if s.exposed and not s.secret}


def module_attributes(module_name: str, *names: str) -> Tuple[ModuleType, Callable[[str], Any]]:
    """``(module, __getattr__)`` for a module that reads hot settings as
    attributes::

        _self, __getattr__ = system_settings.module_attributes(__name__, 'ENABLE_INTERNAL_SHARING')

    Each name is the .env variable of a setting. Python calls a module-level
    ``__getattr__`` for a name the module does not define (PEP 562), so every
    ``_self.NAME`` read calls get() again. A test may still set the name on
    the module to pin a value.
    """
    unknown = [name for name in names if name not in BY_ATTRIBUTE]
    if unknown:
        raise KeyError(f"not a hot setting: {', '.join(unknown)}")
    keys = {name: BY_ATTRIBUTE[name].key for name in names}

    def __getattr__(name: str) -> Any:
        if name not in keys:
            raise AttributeError(f"module {module_name!r} has no attribute {name!r}")
        return get(keys[name])

    __getattr__.hot_names = MappingProxyType(keys)
    return sys.modules[module_name], __getattr__


# --- Admin list and save -------------------------------------------------------

def admin_listed(key) -> bool:
    """Whether GET /admin/settings lists the row: not secret, not managed by
    another API."""
    return key not in SECRET_KEYS


def managed_error(key) -> Optional[str]:
    """The api_error code for a key the generic save refuses, else None."""
    if key in MANAGED_ELSEWHERE:
        return MANAGED_ELSEWHERE[key]
    return None


def clean(key: str, raw) -> Optional[str]:
    """The text the admin save stores for ``raw``, None to clear the saved
    value (empty input), or SettingValueError."""
    s = BY_KEY[key]
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if s.type == BOOLEAN:
        text = str(raw).strip().lower() if not isinstance(raw, bool) else ('true' if raw else 'false')
        if text in TRUE_WORDS:
            return 'true'
        if text in FALSE_WORDS:
            return 'false'
        raise SettingValueError('invalid_boolean_value')
    if s.type == INTEGER:
        text = str(raw).strip()
        try:
            number = int(text)
        except ValueError:
            number = None
        if s.positive and (number is None or number <= 0):
            raise SettingValueError('positive_integer_required')
        if s.non_negative and number is not None and number < 0:
            raise SettingValueError('non_negative_integer_required')
        if number is None:
            raise SettingValueError('invalid_integer_value')
        return text
    if s.type == FLOAT:
        if isinstance(raw, bool):
            raise SettingValueError('invalid_number_value')
        try:
            float(str(raw).strip())
            return str(raw).strip()
        except ValueError:
            raise SettingValueError('invalid_number_value') from None
    if s.key == 'allowed_attachment_extensions':
        parsed = interpret_attachment_extensions(raw)
        if parsed.invalid:
            shown = ', '.join(_shown_entries(parsed.invalid_tokens))
            raise SettingValueError('invalid_attachment_extensions', extensions=shown)
        # Separators without an entry clear the saved value, as empty input does.
        return parsed.normalized or None
    text = str(raw).strip()
    if s.choices:
        text = text.lower()
        if text not in s.choices and s.choice_error:
            code, param = s.choice_error
            raise SettingValueError(code, **({param: ', '.join(s.choices)} if param else {}))
    return text


def save(key: str, text: Optional[str], description: Optional[str] = None):
    """Store a cleaned value (None clears it) with the declared type."""
    from src.models import SystemSetting
    s = BY_KEY[key]
    return SystemSetting.set_setting(key, text, description, s.type)


def seed_rows(logger=None) -> None:
    """Create the row of every hot setting that has none, with no value, so
    .env applies until an administrator saves one."""
    from src.models import SystemSetting
    for s in SETTINGS:
        if not SystemSetting.query.filter_by(key=s.key).first():
            SystemSetting.set_setting(key=s.key, value=None, description=s.description, setting_type=s.type)
            if logger is not None:
                logger.info(f"Initialized {s.key} setting")


# Values that the first start of earlier versions saved in a row that is now a
# hot setting. Such a value hid the .env variable, so a row that still holds
# it, never changed since it was created, is cleared: .env (else the default,
# the same value) applies from then on.
_SEEDED_VALUES = MappingProxyType({
    'asr_timeout_seconds': '1800',
})


def clear_seeded_values(logger=None) -> None:
    from src.database import db
    from src.models import SystemSetting
    changed = False
    for key, seeded in _SEEDED_VALUES.items():
        row = SystemSetting.query.filter_by(key=key).first()
        if row is None or row.value != seeded or not row.created_at or not row.updated_at:
            continue
        if abs((row.updated_at - row.created_at).total_seconds()) > 60:
            continue  # saved by an administrator since
        row.value = None
        row.description = BY_KEY[key].description
        changed = True
        if logger is not None:
            logger.info(f"Cleared the value the first start saved in {key}; .env applies")
    if changed:
        db.session.commit()
