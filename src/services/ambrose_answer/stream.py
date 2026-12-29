"""Capture the request-time answer inputs and stream the answer events."""

from flask import current_app

from src.services.assistant_events import panel_history, recording_events
from src.services.llm import call_chat_completion, get_chat_config, process_streaming_with_thinking
from src.services.llm_settings import get_temperature
from src.services.recording_chat import build_chat_messages
from src.utils.assistant_limits import bounded_history, history_trimmed_event
from src.utils.error_text import describe_error
from src.utils.incognito_logging import incognito_log
from src.utils.localization import request_language

from .contract import contract_for
from .errors import ErrorKind, classify_error, error_event


def _close(stream, contract, app):
    close = getattr(stream, 'close', None)
    if close is None:
        return
    try:
        close()
    except Exception as error:
        if contract.surface == 'incognito':
            incognito_log.error(f"[Incognito Chat] Error closing stream: {describe_error(error)}")
        else:
            app.logger.error(f"Live text chat failed to close its stream: {describe_error(error)}")


def answer_events(request):
    """Return the event iterator for one answer request.

    Everything that needs the request context is captured here, before the
    iterator is returned. The iterator owns the application context and the
    closing of its underlying streams.
    """
    contract = contract_for(request.surface)
    app = current_app._get_current_object()
    language = request_language()
    user = request.user
    user_id = user.id

    chat_temperature = get_temperature('chat')
    model_name = get_chat_config()['model_name']

    raw_history = request.history
    history = bounded_history(raw_history) if isinstance(raw_history, list) else []
    notice = None
    if contract.history_notice_before_answer:
        notice = history_trimmed_event(raw_history, history, language)
    prompt_history = panel_history(history) if contract.panel_history else history

    messages, segments = build_chat_messages(
        request.target, user, request.question, prompt_history, with_sources=True)

    if contract.surface == 'incognito':
        incognito_log.info(
            f"[Incognito Chat] User {user_id} sending message "
            f"({len(request.question)} characters, transcript "
            f"{len(request.target.transcription)} characters, "
            f"{len(history)} earlier messages)")

    def generate():
        ctx = app.app_context()
        ctx.push()
        raw_stream = None
        engine_stream = None
        shaped_stream = None
        try:
            raw_stream = call_chat_completion(
                messages, temperature=chat_temperature, stream=True,
                user_id=user_id, operation_type='chat')
            engine_stream = process_streaming_with_thinking(
                raw_stream, user_id=user_id, operation_type='chat',
                model_name=model_name, app=app)
            shaped_stream = recording_events(engine_stream, segments)

            if notice:
                yield notice
            for event in shaped_stream:
                yield event
            if contract.terminator is not None:
                yield contract.terminator
        except Exception as error:
            kind = classify_error(error)
            if contract.surface == 'incognito':
                if kind is ErrorKind.BUDGET:
                    incognito_log.warning(
                        f"[Incognito Chat] Token budget exceeded for user {user_id}")
                else:
                    incognito_log.error(
                        f"[Incognito Chat] Error during streaming: {describe_error(error)}")
            elif kind is not ErrorKind.BUDGET:
                app.logger.error(f"Live text chat failed: {describe_error(error)}")
            yield error_event(kind, error, contract, language)
        finally:
            _close(shaped_stream, contract, app)
            _close(engine_stream, contract, app)
            _close(raw_stream, contract, app)
            ctx.pop()

    return generate()
