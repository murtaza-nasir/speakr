"""The shared Ambrose answer stream.

Routes authenticate, authorize, validate and resolve a target, then hand one
``AnswerRequest`` to this package. The answer stream itself is owned here:
request-time capture, prompt inputs, engine selection, application-context
lifetime, generator closing, history notices, citations, error classification
and per-surface termination.
"""

from .collect import collect_answer
from .request import AnswerRequest
from .stream import answer_events

__all__ = ['AnswerRequest', 'answer_events', 'collect_answer']
