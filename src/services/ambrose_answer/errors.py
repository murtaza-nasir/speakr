"""One error policy for Ambrose answer streams."""

from enum import Enum

from src.services.budget import TokenBudgetExceeded
from src.utils.error_text import user_error_text
from src.utils.localization import api_error

from .contract import contract_for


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


def error_event(kind, error, contract, language, echo_sources=()):
    """The surface's client-safe error event for a classified failure."""
    if kind is ErrorKind.BUDGET:
        return {'error': str(error), 'budget_exceeded': True}
    if kind is ErrorKind.CONNECTION and contract.connection_error_code is not None:
        return api_error(contract.connection_error_code, language=language)
    if contract.failure_error_code is None:
        return {'error': user_error_text(error, extra_sources=echo_sources)}
    return api_error(contract.failure_error_code, language=language)


def echo_sources(target, question):
    """The request content a provider could repeat in an error."""
    return tuple(value for value in (
        getattr(target, 'transcription', None), getattr(target, 'summary', None),
        getattr(target, 'notes', None), getattr(target, 'title', None),
        getattr(target, 'participants', None), getattr(target, 'original_filename', None),
        question) if isinstance(value, str))


def failure_response(error, surface, *, target=None, question=None):
    """The surface's client-safe JSON payload and status for a failure before the stream starts."""
    contract = contract_for(surface)
    kind = classify_error(error)
    if kind is ErrorKind.CONNECTION and contract.connection_error_code is not None:
        return api_error(contract.connection_error_code), 503
    if contract.failure_error_code is not None:
        return api_error(contract.failure_error_code), 500
    sources = echo_sources(target, question) if contract.failure_echo_sources else ()
    return {'error': user_error_text(error, extra_sources=sources)}, 500
