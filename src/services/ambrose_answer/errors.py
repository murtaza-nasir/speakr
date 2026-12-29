"""One error policy for Ambrose answer streams."""

from enum import Enum

from src.services.budget import TokenBudgetExceeded
from src.utils.localization import api_error


class ErrorKind(str, Enum):
    BUDGET = 'budget'
    CONNECTION = 'connection'
    OTHER = 'other'


_CONNECTION_HINTS = ('connection', 'connect', 'refused')


def classify_error(error):
    """The one classification of budget, connection and other failures."""
    if isinstance(error, TokenBudgetExceeded):
        return ErrorKind.BUDGET
    text = str(error).lower()
    if any(hint in text for hint in _CONNECTION_HINTS):
        return ErrorKind.CONNECTION
    return ErrorKind.OTHER


def error_event(kind, error, contract, language):
    """The surface's client-safe error event for a classified failure."""
    if kind is ErrorKind.BUDGET:
        return {'error': str(error), 'budget_exceeded': True}
    if kind is ErrorKind.CONNECTION:
        return api_error(contract.connection_error_code, language=language)
    return api_error(contract.failure_error_code, language=language)
