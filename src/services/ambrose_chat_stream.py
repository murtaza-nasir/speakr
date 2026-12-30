"""Persist one streaming Ambrose chat turn.

ChatTurnRecorder wraps an answer event iterator, streams the events through
unchanged, and writes the assistant row and chat metadata with short-lived
database sessions. It owns no Flask request context: the route passes the app
and ids, and every write runs inside its own ``app.app_context()`` and
``Session`` scoped to the chat and assistant message.
"""

import json
import re
import time
from datetime import datetime

from sqlalchemy.orm import Session

from src.database import db
from src.models import AmbroseChat, AmbroseChatMessage
from src.services import ambrose_chats as chats
from src.utils.assistant_limits import bounded_memory

MAX_CONTENT_CHARS = 200_000
MAX_THINKING_CHARS = 64_000
MAX_STEPS = 100
MAX_STEPS_BYTES = 32 * 1024
MAX_STEP_LABEL = 160
MAX_STEP_DETAIL = 300
MAX_STEPS_LABEL = 120
MAX_ACTIVITY_SUMMARY = 240
FLUSH_INTERVAL_SECONDS = 1.0
FLUSH_PENDING_CHARS = 2_000
_MAX_OBSERVED_SOURCES = 500

_MISSING = object()
_SAFE_CODE_RE = re.compile(r'^[A-Za-z0-9_.-]{1,40}$')


def _error_code_from_exception(error):
    try:
        from src.services.ambrose_answer.errors import ErrorKind, classify_error
        kind = classify_error(error)
        if kind is ErrorKind.BUDGET:
            return 'budget_exceeded'
        if kind is ErrorKind.CONNECTION:
            return 'llm_connection_failed'
    except Exception:
        pass
    return 'chat_error'


def _error_code_from_event(event):
    if event.get('budget_exceeded'):
        return 'budget_exceeded'
    code = event.get('code')
    if isinstance(code, str) and _SAFE_CODE_RE.fullmatch(code):
        return code
    return 'chat_error'


def _json_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _json_size(value):
    return len(_json_text(value).encode('utf-8'))


def _clean_step(raw):
    if not isinstance(raw, dict):
        return None
    step = {}
    for key in ('id', 'name', 'tool', 'icon', 'label', 'detail', 'status'):
        if key not in raw:
            continue
        value = raw[key]
        if key == 'id':
            if isinstance(value, bool) or not isinstance(value, (int, str)):
                return None
            step['id'] = value[:120] if isinstance(value, str) else value
            continue
        if not isinstance(value, str):
            continue
        if key == 'label':
            step[key] = value[:MAX_STEP_LABEL]
        elif key == 'detail':
            step[key] = value[:MAX_STEP_DETAIL]
        else:
            step[key] = value[:120]
    if 'id' not in step:
        return None
    return step


class ChatTurnRecorder:
    """Wrap answer events for a persisted turn and finalize its rows."""

    def __init__(self, app, chat_id, assistant_message_id, user_id, kind,
                 prior_citation_next=None, user_message_id=_MISSING, user_seq=_MISSING,
                 assistant_seq=_MISSING, title=_MISSING, title_source=_MISSING,
                 history_seqs=None, metadata=None):
        self.app = app
        self.chat_id = chat_id
        self.assistant_message_id = assistant_message_id
        self.user_id = user_id
        self.kind = kind
        self.prior_citation_next = prior_citation_next
        self.user_message_id = user_message_id
        self.user_seq = user_seq
        self.assistant_seq = assistant_seq
        self.title = title
        self.title_source = title_source
        if isinstance(metadata, dict):
            for key in ('user_message_id', 'user_seq', 'assistant_seq', 'title', 'title_source'):
                value = getattr(self, key)
                if value is _MISSING and key in metadata:
                    setattr(self, key, metadata[key])
            if prior_citation_next is None and 'prior_citation_next' in metadata:
                self.prior_citation_next = metadata['prior_citation_next']
            if history_seqs is None and isinstance(metadata.get('history_seqs'), (list, tuple)):
                history_seqs = metadata['history_seqs']
        if isinstance(history_seqs, (list, tuple)):
            self.history_seqs = [seq for seq in history_seqs if isinstance(seq, int) and not isinstance(seq, bool)]
        else:
            self.history_seqs = []

        self._content_parts = []
        self._content_len = 0
        self._content_capped = False
        self._thinking_parts = []
        self._thinking_len = 0
        self._steps = []
        self._steps_label = None
        self._activity_summary = None
        self._agent_step_count = None
        self._keyword_search = False
        self._observed_sources = []
        self._context_usage = None
        self._context_usage_dirty = False
        self._memory = None
        self._memory_dirty = False
        self._memory_start_seq = None
        self._memory_start_dirty = False
        self._truncated = False
        self._storage_limit = False
        self._had_error = False
        self._error_code = None
        self._force_failed = False
        self._stop_seen = False
        self._aborted = False
        self._row_missing = False
        self._deleted = False
        self._finalized = False
        self._final_status = None
        self._events = None
        self._pending_chars = 0
        self._last_flush = time.monotonic()
        self._metadata_loaded = False

    # ---------------------------------------------------------------- storage

    def _short_session(self):
        return _ShortSession(self.app)

    def _ensure_metadata(self):
        if self._metadata_loaded:
            return
        self._metadata_loaded = True
        missing_chat = self.title is _MISSING or self.title_source is _MISSING
        missing_turn = (self.user_message_id is _MISSING or self.user_seq is _MISSING
                        or self.assistant_seq is _MISSING)
        if not missing_chat and not missing_turn:
            return
        try:
            with self._short_session() as session:
                if missing_chat:
                    chat = session.get(AmbroseChat, self.chat_id)
                    if chat is not None:
                        if self.title is _MISSING:
                            self.title = chat.title
                        if self.title_source is _MISSING:
                            self.title_source = chat.title_source
                assistant_seq = None
                if self.assistant_seq is not _MISSING:
                    assistant_seq = self.assistant_seq
                elif self.assistant_message_id is not None:
                    row = session.get(AmbroseChatMessage, self.assistant_message_id)
                    if row is not None and row.chat_id == self.chat_id:
                        assistant_seq = row.seq
                if self.assistant_seq is _MISSING:
                    self.assistant_seq = assistant_seq
                if (self.user_seq is _MISSING or self.user_message_id is _MISSING) and assistant_seq is not None:
                    user_row = session.query(AmbroseChatMessage).filter_by(
                        chat_id=self.chat_id, seq=assistant_seq - 1).first()
                    if user_row is not None:
                        if self.user_seq is _MISSING:
                            self.user_seq = user_row.seq
                        if self.user_message_id is _MISSING:
                            self.user_message_id = user_row.id
                if self.user_message_id is _MISSING:
                    user_row = session.query(AmbroseChatMessage).filter(
                        AmbroseChatMessage.chat_id == self.chat_id,
                        AmbroseChatMessage.role == 'user').order_by(
                            AmbroseChatMessage.seq.desc()).first()
                    if user_row is not None:
                        self.user_message_id = user_row.id
                        if self.user_seq is _MISSING:
                            self.user_seq = user_row.seq
        except Exception:
            self.app.logger.error(
                "Saved Ambrose chat metadata read failed for chat %s message %s",
                self.chat_id, self.assistant_message_id)
        if self.title is _MISSING:
            self.title = None
        if self.title_source is _MISSING:
            self.title_source = 'auto'
        if self.user_message_id is _MISSING:
            self.user_message_id = None
        if self.user_seq is _MISSING:
            self.user_seq = None
        if self.assistant_seq is _MISSING:
            self.assistant_seq = None

    def _current_content(self):
        return ''.join(self._content_parts)

    def _current_thinking(self):
        return ''.join(self._thinking_parts)

    def _steps_json(self):
        return _json_text(self._steps) if self._steps else None

    # ---------------------------------------------------------------- observe

    def _append_content(self, text):
        if not isinstance(text, str) or not text:
            return
        self._pending_chars += len(text)
        room = MAX_CONTENT_CHARS - self._content_len
        if room > 0:
            piece = text[:room]
            self._content_parts.append(piece)
            self._content_len += len(piece)
        if len(text) > room:
            self._content_capped = True
            self._truncated = True
            self._storage_limit = True

    def _append_thinking(self, text):
        if not isinstance(text, str) or not text:
            return
        room = MAX_THINKING_CHARS - self._thinking_len
        if room <= 0:
            return
        piece = text[:room]
        self._thinking_parts.append(piece)
        self._thinking_len += len(piece)

    def _record_source(self, source):
        if not isinstance(source, dict):
            return
        marker = source.get('marker')
        if not isinstance(marker, str) or not marker:
            return
        if len(self._observed_sources) >= _MAX_OBSERVED_SOURCES:
            return
        segment_index = source.get('segment_index')
        if isinstance(segment_index, bool) or not isinstance(segment_index, int):
            segment_index = None
        self._observed_sources.append({
            'marker': marker,
            'segment_index': segment_index,
            'start_time': source.get('start_time'),
            'end_time': source.get('end_time'),
            'speaker': source.get('speaker'),
            'verified': bool(source.get('verified')),
        })

    def _trim_steps(self):
        while len(self._steps) > MAX_STEPS:
            self._steps.pop(1 if len(self._steps) > 2 else 0)
        while len(self._steps) > 1 and _json_size(self._steps) > MAX_STEPS_BYTES:
            self._steps.pop(1 if len(self._steps) > 2 else 0)

    def _upsert_step(self, raw):
        step = _clean_step(raw)
        if step is None:
            return
        step_id = step['id']
        for existing in self._steps:
            if existing.get('id') != step_id and existing.get('status') == 'running':
                existing['status'] = 'done'
        for index, existing in enumerate(self._steps):
            if existing.get('id') == step_id:
                merged = dict(existing)
                merged.update(step)
                self._steps[index] = _clean_step(merged) or step
                break
        else:
            self._steps.append(step)
        self._trim_steps()

    def _record_summary(self, summary):
        if not isinstance(summary, dict):
            return
        label = summary.get('label')
        line = summary.get('line')
        steps = summary.get('steps')
        if isinstance(label, str):
            self._steps_label = label[:MAX_STEPS_LABEL]
        if isinstance(line, str):
            self._activity_summary = line[:MAX_ACTIVITY_SUMMARY]
        if isinstance(steps, int) and not isinstance(steps, bool) and steps >= 0:
            self._agent_step_count = steps

    def _observe(self, event):
        if not isinstance(event, dict):
            return
        if isinstance(event.get('delta'), str):
            self._append_content(event['delta'])
        if isinstance(event.get('content'), str):
            self._append_content(event['content'])
        if isinstance(event.get('thinking'), str):
            self._append_thinking(event['thinking'])
        if 'source' in event:
            self._record_source(event.get('source'))
        if 'agent_step' in event:
            self._upsert_step(event.get('agent_step'))
        if 'agent_summary' in event:
            self._record_summary(event.get('agent_summary'))
        if event.get('search_mode') == 'keyword':
            self._keyword_search = True
        if 'end_of_stream' in event:
            eos = event.get('end_of_stream')
            truncated = event.get('truncated')
            if isinstance(eos, dict) and eos.get('truncated'):
                truncated = True
            if truncated and self._content_len > 0:
                self._truncated = True
        if 'error' in event:
            self._had_error = True
            self._error_code = _error_code_from_event(event)
        if 'context_usage' in event and self.kind == 'ask':
            value = event.get('context_usage')
            if (isinstance(value, int) and not isinstance(value, bool)
                    and 0 <= value <= 100):
                self._context_usage = value
                self._context_usage_dirty = True
        if 'context_compacted' in event and self.kind == 'ask':
            data = event.get('context_compacted')
            if isinstance(data, dict):
                self._memory = bounded_memory(data.get('memory'))
                keep_last = data.get('keep_last') or 0
                if isinstance(keep_last, bool) or not isinstance(keep_last, int) or keep_last < 0:
                    keep_last = 0
                kept = self.history_seqs[-keep_last:] if keep_last else []
                if kept:
                    self._memory_start_seq = kept[0]
                else:
                    self._memory_start_seq = self.user_seq
                self._memory_dirty = True
                self._memory_start_dirty = True
        if 'conversation_memory' in event and self.kind == 'ask':
            value = event.get('conversation_memory')
            if isinstance(value, str):
                self._memory = bounded_memory(value)
                self._memory_dirty = True

    # ---------------------------------------------------------------- control

    def _control_stopped(self):
        try:
            with self._short_session() as session:
                row = session.get(AmbroseChatMessage, self.assistant_message_id)
                if row is None or row.chat_id != self.chat_id:
                    self._row_missing = True
                    self._deleted = True
                    return True
                chat_row = session.get(AmbroseChat, self.chat_id)
                if chat_row is None:
                    self._row_missing = True
                    self._deleted = True
                    return True
                if row.stop_requested:
                    self._stop_seen = True
                    return True
        except Exception:
            self.app.logger.error(
                "Saved Ambrose chat stop check failed for chat %s message %s",
                self.chat_id, self.assistant_message_id)
        return False

    def _flush(self):
        stop = False
        try:
            now = datetime.utcnow()
            content = self._current_content()
            thinking = self._current_thinking()
            steps_json = self._steps_json()
            with self._short_session() as session:
                row = session.get(AmbroseChatMessage, self.assistant_message_id)
                if row is None or row.chat_id != self.chat_id:
                    self._row_missing = True
                    self._deleted = True
                    return True
                chat_row = session.get(AmbroseChat, self.chat_id)
                if chat_row is None:
                    self._row_missing = True
                    self._deleted = True
                    return True
                stop = bool(row.stop_requested)
                row.content = content
                row.thinking = thinking
                row.steps_json = steps_json
                if self._steps_label is not None:
                    row.steps_label = self._steps_label
                if self._activity_summary is not None:
                    row.activity_summary = self._activity_summary
                if self._agent_step_count is not None:
                    row.agent_step_count = self._agent_step_count
                row.keyword_search = bool(self._keyword_search)
                row.updated_at = now
                chat_row.updated_at = now
                if self.kind == 'ask':
                    if self._context_usage is not None:
                        chat_row.context_usage = self._context_usage
                        self._context_usage_dirty = False
                    if self._memory_dirty:
                        chat_row.memory = self._memory
                        self._memory_dirty = False
                    if self._memory_start_dirty:
                        chat_row.memory_start_seq = self._memory_start_seq
                        self._memory_start_dirty = False
                session.commit()
                if stop:
                    self._stop_seen = True
        except Exception:
            self.app.logger.error(
                "Saved Ambrose chat flush failed for chat %s message %s",
                self.chat_id, self.assistant_message_id)
            return False
        finally:
            self._last_flush = time.monotonic()
            self._pending_chars = 0
        return self._row_missing or stop

    def _should_flush(self, terminal):
        return (terminal
                or (time.monotonic() - self._last_flush) >= FLUSH_INTERVAL_SECONDS
                or self._pending_chars >= FLUSH_PENDING_CHARS)

    def _close_upstream(self):
        closer = getattr(self._events, 'close', None)
        if callable(closer):
            try:
                closer()
            except Exception:
                self.app.logger.error(
                    "Saved Ambrose chat upstream close failed for chat %s message %s",
                    self.chat_id, self.assistant_message_id)

    # ---------------------------------------------------------------- finalize

    def _finalize(self):
        if self._finalized:
            return self._final_status
        self._finalized = True
        try:
            with self._short_session() as session:
                row = session.get(AmbroseChatMessage, self.assistant_message_id)
                if row is None or row.chat_id != self.chat_id:
                    self._row_missing = True
                    self._deleted = True
                    return None
                chat_row = session.get(AmbroseChat, self.chat_id)
                if chat_row is None:
                    self._row_missing = True
                    self._deleted = True
                    return None
                db_stop = bool(row.stop_requested)
                content = self._current_content()
                if self._force_failed:
                    status = 'failed'
                elif self._stop_seen or db_stop:
                    status = 'stopped'
                elif self._had_error:
                    status = 'failed'
                elif self._aborted:
                    status = 'interrupted'
                elif self._truncated and content:
                    status = 'truncated'
                elif self._storage_limit:
                    status = 'truncated'
                else:
                    status = 'complete'
                if status == 'truncated' and not content:
                    status = 'complete'
                error_code = None
                if status == 'failed':
                    error_code = self._error_code or 'chat_error'
                elif status == 'truncated' and self._storage_limit:
                    error_code = 'storage_limit'
                prior = self.prior_citation_next
                if prior is None:
                    prior = int(chat_row.citation_next or 1)
                try:
                    sources, next_n = chats.number_citation_sources(
                        content, self._observed_sources, prior_next=prior)
                except Exception:
                    sources, next_n = [], max(int(prior), int(chat_row.citation_next or 1))
                now = datetime.utcnow()
                row.content = content
                row.thinking = self._current_thinking()
                row.steps_json = self._steps_json()
                if self._steps_label is not None:
                    row.steps_label = self._steps_label
                if self._activity_summary is not None:
                    row.activity_summary = self._activity_summary
                if self._agent_step_count is not None:
                    row.agent_step_count = self._agent_step_count
                row.keyword_search = bool(self._keyword_search)
                row.sources_json = _json_text(sources)
                row.status = status
                row.error_code = error_code
                row.finished_at = now
                row.updated_at = now
                chat_row.citation_next = max(int(chat_row.citation_next or 1), int(next_n), int(prior))
                if self.kind == 'ask':
                    if self._context_usage is not None:
                        chat_row.context_usage = self._context_usage
                    if self._memory_dirty:
                        chat_row.memory = self._memory
                    if self._memory_start_dirty:
                        chat_row.memory_start_seq = self._memory_start_seq
                chat_row.updated_at = now
                session.commit()
                if self.assistant_seq is _MISSING or self.assistant_seq is None:
                    self.assistant_seq = row.seq
                self._final_status = status
                return status
        except Exception:
            self.app.logger.error(
                "Saved Ambrose chat finalize failed for chat %s message %s",
                self.chat_id, self.assistant_message_id)
            return None

    def finalize_before_stream(self, error=None):
        """Finalize the assistant row as failed before a stream could start."""
        self._ensure_metadata()
        self._force_failed = True
        self._had_error = True
        self._error_code = _error_code_from_exception(error) if error is not None else 'chat_error'
        return self._finalize()

    def finalize_on_close(self):
        """Finalize an interrupted turn when the response is closed, even unstarted."""
        if self._finalized:
            return self._final_status
        self._ensure_metadata()
        self._aborted = True
        try:
            return self._finalize()
        finally:
            self._close_upstream()

    # ---------------------------------------------------------------- wrap

    def wrap(self, events):
        self._events = events
        self._ensure_metadata()
        return self._stream_events(events)

    def _stream_events(self, events):
        try:
            yield {'chat': {
                'id': self.chat_id,
                'title': self.title,
                'title_source': self.title_source,
                'seq': self.user_seq,
                'assistant_seq': self.assistant_seq,
                'user_message_id': self.user_message_id,
                'assistant_message_id': self.assistant_message_id,
            }}
            for event in events:
                if self._control_stopped():
                    break
                self._observe(event)
                terminal = isinstance(event, dict) and (
                    'end_of_stream' in event or 'error' in event)
                if self._should_flush(terminal):
                    if self._flush():
                        break
                if self._row_missing:
                    break
                yield event
        except GeneratorExit:
            self._aborted = True
            raise
        except BrokenPipeError:
            self._aborted = True
            return
        except Exception as error:
            self._had_error = True
            self._error_code = _error_code_from_exception(error)
            raise
        finally:
            try:
                self._finalize()
            finally:
                self._close_upstream()
        if (self._final_status is not None and not self._aborted
                and not self._row_missing and not self._deleted):
            yield {
                'saved': True,
                'assistant_message_id': self.assistant_message_id,
                'status': self._final_status,
                'seq': self.assistant_seq if self.assistant_seq is not _MISSING else None,
            }


class _ShortSession:
    """A fresh Session(bind=db.engine) inside its own app context."""

    def __init__(self, app):
        self.app = app
        self._context = None
        self._session = None

    def __enter__(self):
        self._context = self.app.app_context()
        self._context.push()
        self._session = Session(bind=db.engine)
        return self._session

    def __exit__(self, exc_type, exc, tb):
        try:
            if self._session is not None:
                if exc_type is not None:
                    try:
                        self._session.rollback()
                    except Exception:
                        pass
                self._session.close()
        finally:
            if self._context is not None:
                self._context.pop()
        return False
