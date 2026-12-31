"""Capture the request-time answer inputs and stream the answer events."""

import os

from flask import current_app

from src.config import settings_spec
from src.models import SystemSetting
from src.services.assistant_events import (agent_user_context, filters_from_request, library_events,
                                           panel_history, recording_events, tools_for_surface)
from src.services.inquire_agent import run_inquire_agent
from src.services.llm import call_chat_completion, get_chat_config, process_streaming_with_thinking
from src.services.llm_settings import get_temperature
from src.services.recording_chat import build_chat_messages, transcript_cut
from src.utils.assistant_limits import bounded_history, history_trimmed_event
from src.utils.error_text import describe_error, log_failure
from src.utils.incognito_logging import incognito_log
from src.utils.localization import request_language

from .contract import contract_for
from .errors import ErrorKind, classify_error, echo_sources, error_event
from .legacy import LegacyInquireContext, legacy_inquire_chat

ENABLE_INQUIRE_MODE = settings_spec.ENABLE_INQUIRE_MODE.read()


def _assistant_library_tools():
    from src.services.inquire_agent import agent_enabled
    return bool(ENABLE_INQUIRE_MODE and agent_enabled())


def _log_target(contract, app):
    return incognito_log if contract.private_log else app.logger


def _close(stream, contract, app):
    close = getattr(stream, 'close', None)
    if close is None:
        return
    try:
        close()
    except Exception as error:
        _log_target(contract, app).error(
            contract.close_error_log.format(detail=describe_error(error)))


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

    target = request.target
    question = request.question
    library = contract.engine == 'library'
    messages = None
    segments = None
    ask_data = None
    ask_filters = None
    ask_context = None
    user_ctx = None
    if library:
        ask_data = request.filters or {}
        ask_filters = filters_from_request(ask_data)
        if contract.log_question_debug:
            # The query text is user content: INFO has lengths and counts only.
            app.logger.info(
                f"Inquire chat - User: {user_id}, Query: {len(question or '')} characters, "
                f"Filters: {dict(ask_filters, speaker_names=len(ask_filters['speaker_names'])) if isinstance(ask_filters, dict) and ask_filters.get('speaker_names') else ask_filters}")
            app.logger.debug(f"Inquire chat query of user {user_id}: '{question}'")
        else:
            app.logger.info(
                f"Saved Ambrose chat - User: {user_id}, Query: {len(question or '')} characters")
        user_ctx = agent_user_context(user, language)
        from src.utils.assistant_name import assistant_identity
        ask_context = LegacyInquireContext(
            app=app, user_id=user_id,
            user_name=user_ctx['name'], user_title=user_ctx['title'],
            user_company=user_ctx['company'],
            user_output_language=user_ctx['output_language'],
            user_zone=user_ctx['timezone'], user_message=question,
            message_history=history, data=ask_data, filters=ask_filters,
            scope_filters=ask_filters, assistant_name=user_ctx['assistant_name'],
            assistant_identity=assistant_identity, on_recordings=request.on_recordings)
    else:
        messages, segments = build_chat_messages(
            target, user, question, prompt_history, with_sources=True)
    redaction_sources = echo_sources(target, question) if contract.failure_echo_sources else ()
    recording_id = getattr(target, 'id', None)

    recording_scope = None
    if not library and contract.library_agent and _assistant_library_tools():
        limit = SystemSetting.get_setting('transcript_length_limit', 30000)
        recording_scope = {
            'messages': messages,
            'recording_id': recording_id,
            'markers': bool(segments),
            'cut': transcript_cut(target, segments, limit),
        }
        user_ctx = agent_user_context(user, language)

    if contract.info_log is not None:
        _log_target(contract, app).info(contract.info_log.format(
            user_id=user_id, question_length=len(question),
            transcript_length=len(target.transcription), history_count=len(history)))

    call_options = {
        'stream': True,
        'user_id': user_id,
        'operation_type': 'chat',
    }
    if contract.transcript_max_tokens:
        call_options['max_tokens'] = int(os.environ.get('CHAT_MAX_TOKENS', '2000'))

    raw_stream = None

    def open_transcript_stream():
        nonlocal raw_stream
        raw_stream = call_chat_completion(
            messages=messages, temperature=chat_temperature, **call_options)
        return raw_stream

    def transcript_events():
        raw = raw_stream if raw_stream is not None else open_transcript_stream()
        yield from process_streaming_with_thinking(
            raw, user_id=user_id, operation_type='chat',
            model_name=model_name, app=app)

    def generate():
        ctx = app.app_context()
        ctx.push()
        engine_stream = None
        shaped_stream = None
        try:
            if library:
                from src.services.inquire_agent import agent_enabled
                mode = request.mode or 'auto'
                if mode != 'rag' and agent_enabled():
                    engine_stream = run_inquire_agent(
                        app, user_id, user_ctx, question, history,
                        ask_data.get('conversation_memory'), ask_filters,
                        legacy_fallback=lambda: legacy_inquire_chat(ask_context),
                        tool_names=tools_for_surface('ask'), on_recordings=request.on_recordings)
                else:
                    engine_stream = legacy_inquire_chat(ask_context)
                if contract.library_stage_events:
                    shaped_stream = library_events(engine_stream, language)
                else:
                    shaped_stream = engine_stream
            elif recording_scope is None:
                if contract.provider_setup_before_notice:
                    open_transcript_stream()
                engine_stream = transcript_events()
                shaped_stream = recording_events(engine_stream, segments)
            else:
                engine_stream = run_inquire_agent(
                    app, user_id, user_ctx, question, [], None, {},
                    legacy_fallback=transcript_events, llm_call=call_chat_completion,
                    tool_names=tools_for_surface('recording'), recording_scope=recording_scope,
                    operation_type='chat', on_recordings=request.on_recordings)
                shaped_stream = recording_events(engine_stream, segments)

            if notice:
                yield notice
            for event in shaped_stream:
                if (contract.failure_echo_sources and isinstance(event, dict)
                        and 'error' in event and 'code' not in event
                        and not event.get('budget_exceeded')):
                    error = RuntimeError(str(event['error']))
                    kind = classify_error(error)
                    event = error_event(kind, error, contract, language, extra_sources=redaction_sources)
                yield event
            if contract.terminator is not None:
                yield contract.terminator
        except Exception as error:
            kind = classify_error(error)
            if kind is ErrorKind.BUDGET:
                if contract.budget_log is not None:
                    _log_target(contract, app).warning(contract.budget_log.format(
                        user_id=user_id, error=error))
            else:
                message = contract.stream_error_log.format(
                    user_id=user_id, recording_id=recording_id)
                if contract.debug_stream_error:
                    log_failure(app.logger, 'error', message, error)
                else:
                    _log_target(contract, app).error(f"{message}: {describe_error(error)}")
            yield error_event(kind, error, contract, language, extra_sources=redaction_sources)
        finally:
            _close(shaped_stream, contract, app)
            if engine_stream is not shaped_stream:
                _close(engine_stream, contract, app)
            if raw_stream is not None:
                _close(raw_stream, contract, app)
            ctx.pop()

    return generate()
