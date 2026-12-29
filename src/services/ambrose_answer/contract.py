"""Explicit per-surface differences of the Ambrose answer contract."""

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class SurfaceContract:
    surface: str
    engine: str
    history_notice_before_answer: bool
    terminator: Optional[str]
    connection_error_code: str
    failure_error_code: str
    panel_history: bool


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

SURFACES = {
    INCOGNITO.surface: INCOGNITO,
    LIVE_TEXT.surface: LIVE_TEXT,
}


def contract_for(surface):
    """The contract for a surface name; unknown names are refused."""
    try:
        return SURFACES[surface]
    except KeyError:
        raise ValueError(f'unknown Ambrose answer surface: {surface}') from None
