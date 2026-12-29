"""Explicit per-surface differences of the Ambrose answer contract."""

from dataclasses import dataclass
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
    library_agent: bool = False
    transcript_max_tokens: bool = False
    failure_echo_sources: bool = False
    library_stage_events: bool = False


INCOGNITO = SurfaceContract(
    surface='incognito',
    engine='transcript_only',
    history_notice_before_answer=True,
    terminator='[DONE]',
    connection_error_code='llm_connection_failed',
    failure_error_code='chat_error',
    panel_history=False,
)

LIVE_TEXT = SurfaceContract(
    surface='live_text',
    engine='transcript_only',
    history_notice_before_answer=True,
    terminator=None,
    connection_error_code='llm_connection_failed',
    failure_error_code='chat_error',
    panel_history=True,
)

RECORDING_PANEL = SurfaceContract(
    surface='recording_panel',
    engine='recording_agent',
    history_notice_before_answer=True,
    terminator=None,
    connection_error_code='llm_connection_failed',
    failure_error_code=None,
    panel_history=True,
    library_agent=True,
    transcript_max_tokens=True,
    failure_echo_sources=True,
)

ASK = SurfaceContract(
    surface='ask',
    engine='library',
    history_notice_before_answer=True,
    terminator=None,
    connection_error_code=None,
    failure_error_code=None,
    panel_history=False,
    failure_echo_sources=True,
    library_stage_events=True,
)

API_V1 = SurfaceContract(
    surface='api_v1',
    engine='library',
    history_notice_before_answer=False,
    terminator=None,
    connection_error_code=None,
    failure_error_code=None,
    panel_history=False,
    failure_echo_sources=True,
    library_stage_events=False,
)

API_V1_RECORDING_CHAT = SurfaceContract(
    surface='api_v1_recording_chat',
    engine='recording_chat',
    history_notice_before_answer=False,
    terminator=None,
    connection_error_code=None,
    failure_error_code='chat_failed',
    panel_history=False,
)

SURFACES = {
    INCOGNITO.surface: INCOGNITO,
    LIVE_TEXT.surface: LIVE_TEXT,
    RECORDING_PANEL.surface: RECORDING_PANEL,
    ASK.surface: ASK,
    API_V1.surface: API_V1,
    API_V1_RECORDING_CHAT.surface: API_V1_RECORDING_CHAT,
}


def contract_for(surface):
    """The contract for a surface name; unknown names are refused."""
    try:
        return SURFACES[surface]
    except KeyError:
        raise ValueError(f'unknown Ambrose answer surface: {surface}') from None
