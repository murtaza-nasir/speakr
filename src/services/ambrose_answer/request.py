"""The input to one Ambrose answer."""

from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class AnswerRequest:
    """One question about a resolved target, independent of the HTTP route.

    The route validates the question and history and resolves the target
    before constructing this frozen snapshot. ``user`` is the authenticated
    user whose settings and account the answer uses.
    """

    surface: str
    target: Any
    question: str
    history: Any = None
    filters: Optional[dict] = None
    mode: Optional[str] = None
    user: Any = None
    with_sources: bool = False
