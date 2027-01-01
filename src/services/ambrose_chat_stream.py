"""Persist one streaming Ambrose chat turn.

ChatTurnRecorder wraps an answer event iterator, streams the events through
unchanged, and writes the assistant row and chat metadata with short-lived
database sessions. It owns no Flask request context: the route passes the app
and ids, and every write runs inside its own ``app.app_context()`` and
``Session``.

Every write checks the turn token of the row. SQLite can give the id of a
deleted row to a new one, and a deleted chat may still have an answer running;
without the check that answer could be written into the chat of another user.

While a turn runs, a thread of the process refreshes the updated_at of its row
(TurnHeartbeat). A streaming row that is no longer refreshed was left by a
process that ended; ambrose_chats.settle_dead_turns closes it.
"""

import json
import re
import threading
import time
from datetime import datetime

from sqlalchemy import update
from sqlalchemy.orm import Session

from src.database import db
from src.models import AmbroseChat, AmbroseChatMessage
from src.services import ambrose_chat_access as chat_access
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
FINALIZE_ATTEMPTS = 3
FINALIZE_RETRY_SECONDS = 0.5
MAX_TURN_SECONDS = 2 * 60 * 60
_MAX_OBSERVED_SOURCES = 500

_SAFE_CODE_RE = re.compile(r'^[A-Za-z0-9_.-]{1,40}$')


def _error_code_from_exception(error):
    from src.services.ambrose_answer.errors import ErrorKind, classify_error
    kind = classify_error(error)
    if kind is ErrorKind.BUDGET:
        return 'budget_exceeded'
    if kind is ErrorKind.CONNECTION:
        return 'llm_connection_failed'
    return 'chat_error'


def _error_code_from_event(event):
    if event.get('budget_exceeded'):
        return 'budget_exceeded'
    code = event.get('code')
    if isinstance(code, str) and _SAFE_CODE_RE.fullmatch(code):
        return code
    return 'chat_error'


def _is_count(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _json_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _json_size(value):
    return len(_json_text(value).encode('utf-8'))


def _clean_step(raw):
    if not isinstance(raw, dict):
        return None
    step_id = raw.get('id')
    if isinstance(step_id, bool) or not isinstance(step_id, (int, str)):
        return None
    step = {'id': step_id[:120] if isinstance(step_id, str) else step_id}
    limits = {'label': MAX_STEP_LABEL, 'detail': MAX_STEP_DETAIL}
    for key in ('name', 'tool', 'icon', 'label', 'detail', 'status'):
        if isinstance(raw.get(key), str):
            step[key] = raw[key][:limits.get(key, 120)]
    return step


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

    def __exit__(self, exc_type, _exc, _tb):
        try:
            if exc_type is not None:
                self._session.rollback()
            self._session.close()
        finally:
            self._context.pop()
        return False


class TurnHeartbeat:
    """Refreshes updated_at of the turns that run in this process.

    One daemon thread, started with the first turn and ended when none is
    left. A turn waits for the model without any event for as long as the
    client timeout of the LLM allows, so its own writes do not show that the
    process is alive.
    """

    def __init__(self, interval=chats.HEARTBEAT_SECONDS):
        self.interval = interval
        self._turns = {}
        self._lock = threading.Lock()
        self._thread = None

    def add(self, app, message_id, token):
        if not token:
            return
        with self._lock:
            self._turns[token] = (message_id, time.monotonic())
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, args=(app,), daemon=True,
                                                name='ambrose-chat-heartbeat')
                self._thread.start()

    def remove(self, token):
        with self._lock:
            self._turns.pop(token, None)

    def beat(self, app):
        oldest = time.monotonic() - MAX_TURN_SECONDS
        with self._lock:
            self._turns = {token: turn for token, turn in self._turns.items() if turn[1] > oldest}
            turns = {token: turn[0] for token, turn in self._turns.items()}
        if not turns:
            return
        with _ShortSession(app) as session:
            session.execute(update(AmbroseChatMessage).where(
                AmbroseChatMessage.id.in_(turns.values()),
                AmbroseChatMessage.turn_token.in_(turns),
                AmbroseChatMessage.status == 'streaming').values(updated_at=datetime.utcnow()))
            session.commit()

    def _run(self, app):
        while True:
            time.sleep(self.interval)
            try:
                self.beat(app)
            except Exception as error:
                app.logger.warning("Saved Ambrose chat heartbeat failed: %s", type(error).__name__)
            with self._lock:
                if not self._turns:
                    self._thread = None
                    return


heartbeat = TurnHeartbeat()


class ChatTurnRecorder:
    """Wrap answer events for a persisted turn and finalize its rows."""

    def __init__(self, app, chat_id, assistant_message_id, user_id, kind, *, turn_token=None,
                 prior_citation_next=1, user_message_id=None, user_seq=None, assistant_seq=None,
                 title=None, title_source='auto', history_seqs=()):
        self.app = app
        self.chat_id = chat_id
        self.assistant_message_id = assistant_message_id
        self.user_id = user_id
        self.kind = kind
        self.turn_token = turn_token
        self.prior_citation_next = prior_citation_next
        self.user_message_id = user_message_id
        self.user_seq = user_seq
        self.assistant_seq = assistant_seq
        self.title = title
        self.title_source = title_source
        self.history_seqs = list(history_seqs)

        self._content_parts = []
        self._content_len = 0
        self._thinking_parts = []
        self._thinking_len = 0
        self._steps = []
        self._steps_label = None
        self._activity_summary = None
        self._agent_step_count = None
        self._keyword_search = False
        self._observed_sources = []
        self._recording_ids = set()
        self._recording_snapshots = {}
        self._context_usage = None
        self._memory = None
        self._memory_dirty = False
        self._memory_start_seq = None
        self._memory_start_dirty = False
        self._truncated = False
        self._storage_limit = False
        self._had_error = False
        self._error_code = None
        self._stop_seen = False
        self._aborted = False
        self._gone = False
        self._finalized = False
        self._final_status = None
        self._events = None
        self._pending_chars = 0
        self._last_flush = time.monotonic()
        heartbeat.add(app, assistant_message_id, turn_token)

    def note_recordings(self, recording_ids, session=None, reported=True):
        """The recordings a tool or a search has just given to the model."""
        ids = chat_access.positive_ids(recording_ids)
        self._recording_ids.update(ids)
        new = ids - set(self._recording_snapshots)
        if not new:
            return
        missing = chat_access.MISSING_RECORDING if reported else None
        if session is not None:
            found = chat_access.recording_snapshots(session, new)
            for recording_id in new:
                self._recording_snapshots[recording_id] = found.get(recording_id, missing)
            return
        try:
            with _ShortSession(self.app) as short:
                found = chat_access.recording_snapshots(short, new)
        except Exception as error:
            self._log('recording snapshot', error)
            return
        for recording_id in new:
            self._recording_snapshots[recording_id] = found.get(recording_id, missing)

    # ---------------------------------------------------------------- storage

    def _rows(self, session):
        """(assistant row, chat row) of this turn, or (None, None) when they are gone."""
        row = session.get(AmbroseChatMessage, self.assistant_message_id)
        chat = session.get(AmbroseChat, self.chat_id)
        if (row is None or chat is None or row.chat_id != self.chat_id
                or row.turn_token != self.turn_token or chat.user_id != self.user_id):
            self._gone = True
            return None, None
        return row, chat

    def _write(self, session, row, chat, now):
        """The state of the turn so far, on both rows."""
        row.content = ''.join(self._content_parts)
        row.thinking = ''.join(self._thinking_parts)
        row.steps_json = _json_text(self._steps) if self._steps else None
        row.steps_label = self._steps_label
        row.activity_summary = self._activity_summary
        row.agent_step_count = self._agent_step_count
        row.keyword_search = self._keyword_search
        row.updated_at = now
        chat.updated_at = now
        if self.kind == 'ask':
            if self._context_usage is not None:
                chat.context_usage = self._context_usage
            if self._memory_dirty:
                chat.memory = self._memory
            if self._memory_start_dirty:
                chat.memory_start_seq = self._memory_start_seq
        chat_access.record_use(session, row, chat, self._recording_ids,
                               snapshots=self._recording_snapshots)

    def _lost(self, session, row, chat):
        choice = chat_access.policy()
        if choice == chat_access.KEEP:
            return False, choice
        return chat_access.lost_for_turn(
            session, chat, row, self._recording_ids, self._recording_snapshots, choice=choice), choice

    # ---------------------------------------------------------------- observe

    def _append_content(self, text):
        self._pending_chars += len(text)
        piece = text[:MAX_CONTENT_CHARS - self._content_len]
        self._content_parts.append(piece)
        self._content_len += len(piece)
        if len(piece) < len(text):
            self._truncated = True
            self._storage_limit = True

    def _append_thinking(self, text):
        piece = text[:MAX_THINKING_CHARS - self._thinking_len]
        self._thinking_parts.append(piece)
        self._thinking_len += len(piece)

    def _record_source(self, source):
        if not isinstance(source, dict) or len(self._observed_sources) >= _MAX_OBSERVED_SOURCES:
            return
        if isinstance(source.get('marker'), str) and source['marker']:
            self._observed_sources.append(chats.segment_reference(source))

    def _trim_steps(self):
        while len(self._steps) > MAX_STEPS or (
                len(self._steps) > 1 and _json_size(self._steps) > MAX_STEPS_BYTES):
            self._steps.pop(1 if len(self._steps) > 2 else 0)

    def _upsert_step(self, raw):
        step = _clean_step(raw)
        if step is None:
            return
        for existing in self._steps:
            if existing['id'] != step['id'] and existing.get('status') == 'running':
                existing['status'] = 'done'
        for existing in self._steps:
            if existing['id'] == step['id']:
                existing.update(step)
                break
        else:
            self._steps.append(step)
        self._trim_steps()

    def _record_summary(self, summary):
        if not isinstance(summary, dict):
            return
        if isinstance(summary.get('label'), str):
            self._steps_label = summary['label'][:MAX_STEPS_LABEL]
        if isinstance(summary.get('line'), str):
            self._activity_summary = summary['line'][:MAX_ACTIVITY_SUMMARY]
        if _is_count(summary.get('steps')):
            self._agent_step_count = summary['steps']

    def _record_compaction(self, data):
        if not isinstance(data, dict):
            return
        self._memory = bounded_memory(data.get('memory'))
        keep_last = data.get('keep_last') if _is_count(data.get('keep_last')) else 0
        kept = self.history_seqs[-keep_last:] if keep_last else []
        self._memory_start_seq = kept[0] if kept else self.user_seq
        self._memory_dirty = True
        self._memory_start_dirty = True

    def _observe(self, event):
        if not isinstance(event, dict):
            return
        for key in ('delta', 'content'):
            if isinstance(event.get(key), str):
                self._append_content(event[key])
        if isinstance(event.get('thinking'), str):
            self._append_thinking(event['thinking'])
        if 'source' in event:
            self._record_source(event['source'])
        if 'agent_step' in event:
            self._upsert_step(event['agent_step'])
        if 'agent_summary' in event:
            self._record_summary(event['agent_summary'])
        if event.get('search_mode') == 'keyword':
            self._keyword_search = True
        if 'end_of_stream' in event:
            end = event['end_of_stream']
            truncated = event.get('truncated') or (isinstance(end, dict) and end.get('truncated'))
            if truncated and self._content_len > 0:
                self._truncated = True
        if 'error' in event:
            self._had_error = True
            self._error_code = _error_code_from_event(event)
        if self.kind != 'ask':
            return
        usage = event.get('context_usage')
        if _is_count(usage) and usage <= 100:
            self._context_usage = usage
        if 'context_compacted' in event:
            self._record_compaction(event['context_compacted'])
        if isinstance(event.get('conversation_memory'), str):
            self._memory = bounded_memory(event['conversation_memory'])
            self._memory_dirty = True

    # ---------------------------------------------------------------- write

    def _flush(self):
        """Store the partial answer; True when the turn must end (stopped or deleted)."""
        try:
            with _ShortSession(self.app) as session:
                row, chat = self._rows(session)
                if row is None:
                    return True
                lost, choice = self._lost(session, row, chat)
                if lost:
                    chat_access.lost_turn(session, self.chat_id, self.assistant_message_id, choice=choice)
                    session.commit()
                    self._gone = True
                    return True
                self._stop_seen = bool(row.stop_requested)
                self._write(session, row, chat, datetime.utcnow())
                session.commit()
                self._memory_dirty = False
                self._memory_start_dirty = False
        except Exception as error:
            # A busy database: the next flush or the end of the turn writes it.
            self._log('flush', error)
        finally:
            self._last_flush = time.monotonic()
            self._pending_chars = 0
        return self._stop_seen

    def _should_flush(self, event):
        terminal = isinstance(event, dict) and ('end_of_stream' in event or 'error' in event)
        return (terminal
                or time.monotonic() - self._last_flush >= FLUSH_INTERVAL_SECONDS
                or self._pending_chars >= FLUSH_PENDING_CHARS)

    def _log(self, action, error):
        self.app.logger.error("Saved Ambrose chat %s failed for chat %s message %s: %s",
                              action, self.chat_id, self.assistant_message_id, type(error).__name__)

    def _close_upstream(self):
        closer = getattr(self._events, 'close', None)
        if callable(closer):
            try:
                closer()
            except Exception as error:
                self._log('upstream close', error)

    # ---------------------------------------------------------------- finalize

    def _outcome(self, stop_requested):
        """(status, error code) of the finished turn."""
        if self._stop_seen or stop_requested:
            return 'stopped', None
        if self._had_error:
            return 'failed', self._error_code or 'chat_error'
        if self._aborted:
            return 'interrupted', None
        if self._truncated and self._content_len:
            return 'truncated', 'storage_limit' if self._storage_limit else None
        return 'complete', None

    def _store_result(self):
        with _ShortSession(self.app) as session:
            row, chat = self._rows(session)
            if row is None:
                return None
            now = datetime.utcnow()
            status, error_code = self._outcome(row.stop_requested)
            sources, next_number = chats.number_citation_sources(
                ''.join(self._content_parts), self._observed_sources, prior_next=self.prior_citation_next)
            self.note_recordings(
                (s['recording_id'] for s in sources if s['kind'] == 'library'), session=session, reported=False)
            lost, choice = self._lost(session, row, chat)
            if lost:
                chat_access.lost_turn(session, self.chat_id, self.assistant_message_id, choice=choice)
                session.commit()
                self._gone = True
                return None
            self._write(session, row, chat, now)
            row.sources_json = _json_text(sources)
            row.status = status
            row.error_code = error_code
            row.finished_at = now
            chat.citation_next = max(chat.citation_next or 1, next_number)
            session.commit()
            return status

    def _finalize(self):
        if self._finalized:
            return self._final_status
        self._finalized = True
        try:
            for attempt in range(1, FINALIZE_ATTEMPTS + 1):
                try:
                    self._final_status = self._store_result()
                    break
                except Exception as error:
                    self._log('finalize', error)
                    if attempt < FINALIZE_ATTEMPTS:
                        time.sleep(FINALIZE_RETRY_SECONDS)
        finally:
            heartbeat.remove(self.turn_token)
        return self._final_status

    def finalize_before_stream(self, error):
        """Finalize the assistant row as failed before a stream could start."""
        self._had_error = True
        self._error_code = _error_code_from_exception(error)
        return self._finalize()

    def finalize_on_close(self):
        """Finalize an interrupted turn when the response is closed, even unstarted."""
        if self._finalized:
            return self._final_status
        self._aborted = True
        try:
            return self._finalize()
        finally:
            self._close_upstream()

    # ---------------------------------------------------------------- wrap

    def wrap(self, events):
        self._events = events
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
                self._observe(event)
                if self._should_flush(event) and self._flush():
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
        if self._final_status is not None and not self._gone:
            yield {
                'saved': True,
                'assistant_message_id': self.assistant_message_id,
                'status': self._final_status,
                'seq': self.assistant_seq,
            }
