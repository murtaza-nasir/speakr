"""Explicit per-surface differences of the Ambrose answer contract."""

from dataclasses import dataclass, replace
from typing import Optional


@dataclass(frozen=True)
class SurfaceContract:
    surface: str
    engine: str
    history_notice_before_answer: bool
    terminator: Optional[str]
    connection_error_code: Optional[str]
    failure_error_code: Optional[str]
    panel_history: bool
    close_error_log: str
    stream_error_log: str
    library_agent: bool = False
    transcript_max_tokens: bool = False
    failure_echo_sources: bool = False
    library_stage_events: bool = False
    provider_setup_before_notice: bool = False
    private_log: bool = False
    info_log: Optional[str] = None
    budget_log: Optional[str] = None
    debug_stream_error: bool = False
    log_question_debug: bool = False


INCOGNITO = SurfaceContract(
    surface='incognito',
    engine='transcript_only',
    history_notice_before_answer=True,
    terminator='[DONE]',
    connection_error_code='llm_connection_failed',
    failure_error_code='chat_error',
    panel_history=False,
    close_error_log='[Incognito Chat] Error closing stream: {detail}',
    stream_error_log='[Incognito Chat] Error during streaming',
    provider_setup_before_notice=True,
    private_log=True,
    info_log=('[Incognito Chat] User {user_id} sending message '
              '({question_length} characters, transcript '
              '{transcript_length} characters, '
              '{history_count} earlier messages)'),
    budget_log='[Incognito Chat] Token budget exceeded for user {user_id}',
)

LIVE_TEXT = SurfaceContract(
    surface='live_text',
    engine='transcript_only',
    history_notice_before_answer=True,
    terminator=None,
    connection_error_code='llm_connection_failed',
    failure_error_code='chat_error',
    panel_history=True,
    close_error_log='Live text chat failed to close its stream: {detail}',
    stream_error_log='Live text chat failed',
    provider_setup_before_notice=True,
)

RECORDING_PANEL = SurfaceContract(
    surface='recording_panel',
    engine='recording_agent',
    history_notice_before_answer=True,
    terminator=None,
    connection_error_code='llm_connection_failed',
    failure_error_code=None,
    panel_history=True,
    close_error_log='Recording chat failed to close its stream: {detail}',
    stream_error_log='Error during chat stream generation for recording {recording_id}',
    library_agent=True,
    transcript_max_tokens=True,
    failure_echo_sources=True,
    budget_log='Token budget exceeded for user {user_id}: {error}',
    debug_stream_error=True,
)

ASK = SurfaceContract(
    surface='ask',
    engine='library',
    history_notice_before_answer=True,
    terminator=None,
    connection_error_code=None,
    failure_error_code=None,
    panel_history=False,
    close_error_log='Inquire chat failed to close its stream: {detail}',
    stream_error_log='Inquire chat failed for user {user_id}',
    failure_echo_sources=True,
    library_stage_events=True,
    budget_log='Token budget exceeded for user {user_id}: {error}',
    debug_stream_error=True,
    log_question_debug=True,
)

API_V1 = SurfaceContract(
    surface='api_v1',
    engine='library',
    history_notice_before_answer=False,
    terminator=None,
    connection_error_code=None,
    failure_error_code=None,
    panel_history=False,
    close_error_log='Inquire chat failed to close its stream: {detail}',
    stream_error_log='Inquire chat failed for user {user_id}',
    failure_echo_sources=True,
    library_stage_events=False,
    budget_log='Token budget exceeded for user {user_id}: {error}',
    debug_stream_error=True,
    log_question_debug=True,
)

# Saved Ambrose chats reuse the recording panel and Ask engines but log no
# question text, answer text or raw provider error at INFO or above. At DEBUG the
# engines log content, as for every other chat (docs/admin-guide/privacy.md).
SAVED_RECORDING = replace(
    RECORDING_PANEL,
    surface='saved_recording',
    budget_log='Saved Ambrose chat token budget exceeded for user {user_id}',
    debug_stream_error=False,
    log_question_debug=False,
)

SAVED_ASK = replace(
    ASK,
    surface='saved_ask',
    budget_log='Saved Ambrose chat token budget exceeded for user {user_id}',
    debug_stream_error=False,
    log_question_debug=False,
)

API_V1_RECORDING_CHAT = SurfaceContract(
    surface='api_v1_recording_chat',
    engine='recording_chat',
    history_notice_before_answer=False,
    terminator=None,
    connection_error_code=None,
    failure_error_code='chat_failed',
    panel_history=False,
    close_error_log='Recording chat failed to close its stream: {detail}',
    stream_error_log='Error during chat stream generation for recording {recording_id}',
    debug_stream_error=True,
)

SURFACES = {
    INCOGNITO.surface: INCOGNITO,
    LIVE_TEXT.surface: LIVE_TEXT,
    RECORDING_PANEL.surface: RECORDING_PANEL,
    ASK.surface: ASK,
    API_V1.surface: API_V1,
    API_V1_RECORDING_CHAT.surface: API_V1_RECORDING_CHAT,
    SAVED_RECORDING.surface: SAVED_RECORDING,
    SAVED_ASK.surface: SAVED_ASK,
}


def contract_for(surface):
    """The contract for a surface name; unknown names are refused."""
    try:
        return SURFACES[surface]
    except KeyError:
        raise ValueError(f'unknown Ambrose answer surface: {surface}') from None
