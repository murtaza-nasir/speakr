"""Collect one non-streaming Ambrose answer from the answer event stream."""

import re
from contextlib import closing

from flask import current_app

from src.database import db
from src.models import Recording
from src.services.citations import parse_sources
from src.services.llm import TokenBudgetExceeded, call_chat_completion
from src.services.llm_settings import get_temperature
from src.services.recording_chat import build_chat_messages
from src.utils.assistant_limits import bounded_history
from src.utils.error_text import log_failure
from src.utils.localization import request_language

from .contract import contract_for
from .errors import failure_response
from .stream import answer_events

_RECORDING_LINK = re.compile(r'\[([^\]]+)\]\(/recordings/(\d+)(?:\?t=(\d+(?:\.\d+)?))?\)')


def _readable_recording_ids(filters):
    filters = filters or {}
    raw = filters.get('filter_recording_ids')
    if raw is None:
        raw = filters.get('recording_ids')
    if not isinstance(raw, (list, tuple, set)):
        return set()
    readable = set()
    for value in raw:
        try:
            readable.add(int(value))
        except (TypeError, ValueError):
            continue
    return readable


def _shape_citations(text, readable):
    citations, numbers = [], {}

    def cite(match):
        recording_id = int(match.group(2))
        if recording_id not in readable:
            return match.group(1)
        start_time = float(match.group(3)) if match.group(3) else None
        key = (recording_id, start_time)
        if key not in numbers:
            recording = db.session.get(Recording, recording_id)
            numbers[key] = len(citations) + 1
            citations.append({
                'n': numbers[key],
                'recording_id': recording_id,
                'title': recording.title if recording else None,
                'start_time': start_time,
                'quote': None,
                'url': f'/recordings/{recording_id}' + (f'?t={match.group(3)}' if match.group(3) else ''),
            })
        return f'[{numbers[key]}]'

    return _RECORDING_LINK.sub(cite, text), citations


def _mode_used(request):
    from src.services.inquire_agent import agent_enabled
    mode = request.mode or 'auto'
    return 'agent' if mode != 'rag' and agent_enabled() else 'rag'


def _recording_chat_answer(request):
    app = current_app._get_current_object()
    language = request_language()
    user = request.user
    target = request.target
    question = request.question
    filters = request.filters if isinstance(request.filters, dict) else {}
    with_sources = request.with_sources or bool(filters.get('with_sources', False))
    raw_history = request.history
    history = bounded_history(raw_history) if isinstance(raw_history, list) else []
    messages, segments = build_chat_messages(
        target, user, question, history, with_sources=with_sources)
    try:
        completion = call_chat_completion(
            messages, temperature=get_temperature('chat'), user_id=user.id, operation_type='chat')
        reply = completion.choices[0].message.content
    except TokenBudgetExceeded as error:
        app.logger.warning(f"Token budget exceeded for user {user.id}: {error}")
        return {'error': str(error), 'code': 'token_budget_exceeded', 'budget_exceeded': True}
    except Exception as error:
        log_failure(app.logger, 'error', f"Chat error for recording {getattr(target, 'id', None)}", error)
        payload, _status = failure_response(error, request.surface, language=language)
        return payload
    sources = []
    if with_sources and segments:
        reply, sources = parse_sources(reply, segments)
    return {'response': reply, 'sources': sources}


def collect_answer(request):
    """Return the non-streaming API v1 result for one answer request.

    Recording Chat answers directly; library answers consume the shared
    event stream and collect its answer, citations and metadata.
    """
    contract = contract_for(request.surface)
    if contract.engine == 'recording_chat':
        return _recording_chat_answer(request)
    events = answer_events(request)
    answer, steps, error, keyword_search = [], 0, None, None
    with closing(events):
        for event in events:
            if not isinstance(event, dict):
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
        return {'error': error}
    text, citations = _shape_citations(text, _readable_recording_ids(request.filters))
    result = {
        'answer': text,
        'citations': citations,
        'mode_used': _mode_used(request),
        'steps': steps,
        'usage': None,
    }
    if keyword_search is not None:
        result['search_mode'] = 'keyword'
        result['degraded_reason'] = keyword_search
    return result
