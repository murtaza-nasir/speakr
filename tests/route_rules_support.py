"""One request of one caller to one route, and what it changed.

The route rule tests (tests/test_route_rules.py) ask every route of
app.url_map as every kind of caller. This module holds the parts they need:

- open_world(): an empty database inside one transaction, which is rolled back
  at the end, so the tests see no rows of other tests and leave none behind;
- estate(): one row of every kind that belongs to a user;
- World.ask(): one request inside a savepoint. It returns the answer and the
  rows that were inserted, changed or deleted, and undoes them.

External services (model, transcription, storage, mail, HTTP) are replaced,
and a call to one of them is part of the result.
"""
import base64
import gc
import hashlib
import itertools
import json
import os
import queue
import re
import secrets
import shutil
import tempfile
import threading
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from io import BytesIO
from unittest.mock import MagicMock, patch

import httpx
import numpy
import requests
import zlib
from flask_sqlalchemy import SQLAlchemy
from flask_sqlalchemy.session import Session as FlaskSession
from sqlalchemy import event
from sqlalchemy.schema import sort_tables

from src import models
from src.app import app, bcrypt, db
from src.services import recording_access
from src.services.storage import AudioDeliveryResult, MaterializedFile, StoredObject
from src.utils.token_auth import hash_token

MISSING = 1_987_654_321
MISSING_TEXT = "f" * 32
PASSWORD = "Passw0rd!x"
CSRF_RAW = "c" * 40
SEGMENTS = [{"speaker": "SPEAKER_00", "sentence": "Hello there.", "start_time": 0.0, "end_time": 1.0},
            {"speaker": "SPEAKER_01", "sentence": "Good morning.", "start_time": 1.0, "end_time": 2.0}]

# Not part of any rule: the audit log is written about every caller, and these
# columns only say when a row was used.
IGNORED_TABLES = {"audit_event"}
IGNORED_COLUMNS = {"updated_at", "last_used_at", "last_seen_at", "last_used"}

_WRITE = re.compile(r'^\s*(INSERT\s+(?:OR\s+\w+\s+)?INTO|UPDATE|DELETE\s+FROM)\s+"?(\w+)"?', re.I)


# --- the database: one transaction, never committed ------------------------------------

class _BoundEngine:
    """db.engine for code that opens a connection of its own: the connection of the test."""

    def __init__(self, engine, conn):
        self._engine, self._conn, self._thread = engine, conn, threading.get_ident()

    def __getattr__(self, name):
        return getattr(self._engine, name)

    @contextmanager
    def begin(self):
        if threading.get_ident() != self._thread:
            with self._engine.begin() as conn:
                yield conn
            return
        with self._conn.begin_nested():
            yield self._conn

    connect = begin


class _RequestSession:
    """The methods of the application's sessions while a world is open: every
    session works in a savepoint of the one connection.

    A job is queued on a session of its own while the request's session is
    open, so its savepoint lies inside that of the request. A session that
    wrote nothing is therefore committed where it would be rolled back: its
    end must not undo what the inner one committed.
    """
    current = None

    @classmethod
    @contextmanager
    def installed(cls, conn):
        original = {name: getattr(FlaskSession, name) for name in ("get_bind", "commit", "rollback", "close")}
        thread = threading.get_ident()

        def get_bind(self, mapper=None, clause=None, bind=None, **kwargs):
            # The background threads of the application keep the real database
            if bind is not None or threading.get_ident() != thread:
                return original["get_bind"](self, mapper, clause, bind, **kwargs)
            cls.current = self
            self.info["world"] = True
            return conn

        def unwritten(self):
            return ("world" in self.info and "wrote" not in self.info and self.is_active and self.in_transaction())

        def commit(self):
            original["commit"](self)
            self.info.pop("wrote", None)

        def rollback(self):
            if unwritten(self):
                self.expunge_all()
                return original["commit"](self)
            self.info.pop("wrote", None)
            return original["rollback"](self)

        def close(self):
            if unwritten(self):
                self.expunge_all()
                original["commit"](self)
            self.info.pop("wrote", None)
            return original["close"](self)

        with patch.multiple(FlaskSession, create=True, get_bind=get_bind, commit=commit, rollback=rollback,
                            close=close):
            yield
        cls.current = None


@dataclass
class Effect:
    table: str
    kind: str                       # '+' inserted, '-' deleted, '~' changed
    before: dict = None
    after: dict = None
    columns: tuple = ()

    @property
    def row(self):
        return self.after or self.before

    def keys(self):
        """'+table', '-table', or 'table.column' for each changed column."""
        return {f"{self.table}.{c}" for c in self.columns} if self.kind == "~" else {self.kind + self.table}


@dataclass
class Answer:
    status: int
    text: str
    location: str = ""
    effects: list = field(default_factory=list)
    calls: tuple = ()               # external services that were called
    session: dict = field(default_factory=dict)
    asked: set = field(default_factory=set)     # {(recording id, effect, allowed)} of src/services/recording_access.py

    @property
    def ok(self):
        return self.status < 300

    @property
    def refused(self):
        """No access: 401, 403, 404, or the redirect to the sign-in page."""
        return self.status in (401, 403, 404) or self.to_sign_in

    @property
    def to_sign_in(self):
        return self.status == 302 and self.location.split("?")[0] == "/login"

    def json(self):
        try:
            return json.loads(self.text)
        except ValueError:
            return None

    @property
    def code(self):
        body = self.json()
        return body.get("code") if isinstance(body, dict) else None

    def keys(self):
        return set().union(*(e.keys() for e in self.effects)) | {f"@{c}" for c in self.calls}

    def __str__(self):
        return f"{self.status} {self.text[:200]} {sorted(self.keys())}"


# --- callers -------------------------------------------------------------------------------

@dataclass(frozen=True)
class Caller:
    name: str
    user: int = None
    token: str = None               # sent as Authorization: Bearer
    cookie: str = None              # the session cookie
    scopes: frozenset = None        # None: not limited by scopes
    expires: datetime = None

    @property
    def is_token(self):
        return self.token is not None


class World:
    def __init__(self, conn):
        self.conn = conn
        self.calls = []
        self.written = set()
        self.rows = {}
        self.estates = {}
        self.users = {}
        self.sso_tokens = {}
        self.requests = 0

    # --- rows

    def _read(self, table):
        keys = [c.name for c in table.primary_key.columns]
        return {tuple(r[k] for k in keys): dict(r) for r in self.conn.execute(table.select()).mappings()}

    def remember(self):
        self.rows = {t.name: self._read(t) for t in db.metadata.tables.values() if t.name not in IGNORED_TABLES}
        self.raw = {name: self._raw(name) for name in self.rows}
        self.written.clear()

    def _raw(self, name):
        return sorted(repr(tuple(row)) for row in self.conn.exec_driver_sql(f'SELECT * FROM "{name}"'))

    def _effects(self):
        if not self.written:
            return []
        # A deletion can delete or change rows of other tables by foreign key
        names = set(self.rows) if any(op == "D" for op, _ in self.written) else {t for _, t in self.written}
        out = []
        for name in sorted(names & set(self.rows)):
            if self._raw(name) == self.raw[name]:
                continue
            before, after = self.rows[name], self._read(db.metadata.tables[name])
            if before == after:
                continue
            out += [Effect(name, "+", after=after[k]) for k in after.keys() - before.keys()]
            out += [Effect(name, "-", before=before[k]) for k in before.keys() - after.keys()]
            for k in before.keys() & after.keys():
                changed = tuple(c for c in after[k] if after[k][c] != before[k][c] and c not in IGNORED_COLUMNS)
                if changed:
                    out.append(Effect(name, "~", before[k], after[k], changed))
        return out

    def parties(self, table, row):
        """The users a row belongs to: named in it, the owner of its recording,
        webhook or speaker, or who administers the group."""
        if table == "user":
            return {row["id"]}
        if table == "group":
            return {m["user_id"] for m in self.rows["group_membership"].values()
                    if m["group_id"] == row["id"] and m["role"] == "admin"}
        found = set()
        for column in db.metadata.tables[table].columns:
            value = row.get(column.name)
            if value is None:
                continue
            for key in column.foreign_keys:
                target = key.column.table.name
                if target == "user":
                    found.add(value)
                elif target in ("recording", "webhook", "speaker", "group"):
                    parent = self.rows[target].get((value,))
                    if parent:
                        found |= self.parties(target, parent)
        return found

    def references(self, table, row, columns=None):
        """(column, table, row) of every existing row this row points to."""
        for column in db.metadata.tables[table].columns:
            if columns is not None and column.name not in columns:
                continue
            for key in column.foreign_keys:
                target = self.rows[key.column.table.name].get((row.get(column.name),))
                if target:
                    yield column.name, key.column.table.name, target

    # --- requests

    def prepare(self, endpoint, ids):
        """The files a request uses up; the rollback brings back rows only."""
        from src.api import api_v1_parity, recording_sessions
        with app.app_context():
            if endpoint.startswith("recording_sessions."):
                for session in (ids["session"], ids["sliced"]):
                    folder = recording_sessions._session_dir(session)
                    shutil.rmtree(folder, ignore_errors=True)
                    os.makedirs(folder)
                    with open(os.path.join(folder, "chunk-000001.bin"), "wb") as chunk:
                        chunk.write(WAV)
            elif endpoint == "api_v1.v1_native_sso_exchange_code":
                challenge = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
                return {**ids, "sso_code": api_v1_parity.issue_native_sso_code(ids["user"], challenge, NATIVE_REDIRECT)}
        return ids

    def ask(self, caller, method, url, body=None, csrf=True):
        """One request; body is a dict with json, form, files, data or query."""
        self.requests += 1
        self.calls.clear()
        self.written.clear()
        kwargs = dict(headers={})
        if caller.token:
            kwargs["headers"]["Authorization"] = f"Bearer {caller.token}"
        elif csrf:
            kwargs["headers"]["X-CSRFToken"] = csrf_token()
        body = body or {}
        if "json" in body:
            kwargs["json"] = body["json"]
        if "form" in body or "files" in body:
            kwargs["data"] = {**body.get("form", {}),
                              **{k: (BytesIO(content), name) for k, (content, name) in body.get("files", {}).items()}}
            if body.get("files"):
                kwargs["content_type"] = "multipart/form-data"
        if "data" in body:
            kwargs["data"], kwargs["content_type"] = body["data"], "application/octet-stream"
        if "query" in body:
            kwargs["query_string"] = body["query"]
        kwargs["headers"].update(body.get("headers", {}))
        savepoint = self.conn.begin_nested()
        client = app.test_client()
        asked = set()
        try:
            if caller.cookie:
                client.set_cookie(app.config.get("SESSION_COOKIE_NAME", "session"), caller.cookie)
            with _noting_effects(asked):
                response = client.open(url, method=method, **kwargs)
                text = response.get_data().decode("utf-8", "replace")
            session = {}
            if response.headers.get("Set-Cookie"):
                with client.session_transaction() as sess:
                    session = dict(sess)
            answer = Answer(response.status_code, text, response.headers.get("Location", ""), self._effects(),
                            tuple(sorted(set(self.calls))), session, asked)
            response.close()
        finally:
            settings = any(t == "system_setting" for _, t in self.written)
            savepoint.rollback()
            if settings:
                _forget_settings()
        return answer


@contextmanager
def _noting_effects(asked):
    """Add every (recording id, effect, whether it is allowed) that recording_access is asked for."""
    answer = recording_access.AccessContext._refused

    def listen(context, effect, channel, facts):
        refused = answer(context, effect, channel, facts)
        row = context.recording or facts.get("job") or facts.get("share")
        if row is not None:
            asked.add((getattr(row, "recording_id", None) or row.id, effect, refused is None))
        return refused

    with patch.object(recording_access.AccessContext, "_refused", listen):
        yield


_serializer = None


def _sign(session):
    global _serializer
    if _serializer is None:
        _serializer = app.session_interface.get_signing_serializer(app)
    return _serializer.dumps(session)


def session_cookie(login_id=None):
    """A session cookie: signed in, or only with the CSRF secret."""
    session = {"csrf_token": CSRF_RAW}
    if login_id is not None:
        session.update(_user_id=login_id, _fresh=True)
    return _sign(session)


def csrf_token():
    from itsdangerous import URLSafeTimedSerializer
    return URLSafeTimedSerializer(app.secret_key, salt="wtf-csrf-token").dumps(CSRF_RAW)


def _forget_settings():
    from src.models import system
    system._SYSTEM_SETTING_CACHE_GENERATION += 1
    from src.services import llm_config
    llm_config.clear_client_cache()


def _empty(conn):
    """Delete every row inside the transaction; circular references are cleared first."""
    tables = sort_tables([t for t in db.metadata.tables.values() if t.name not in IGNORED_TABLES | {"system_setting"}],
                         skip_fn=lambda key: key.parent.nullable)
    for table in tables:
        loose = {c.name: None for c in table.columns if c.foreign_keys and c.nullable and not c.primary_key}
        if loose:
            conn.execute(table.update().values(loose))
    for table in reversed(tables):
        conn.execute(table.delete())


@contextmanager
def open_world():
    with app.app_context():
        engine = db.engine
    conn = engine.connect()
    sqlite = engine.dialect.name == "sqlite"
    outer = conn.begin()
    raw = conn.connection.dbapi_connection
    if sqlite:
        # The driver starts and ends no transaction by itself, so savepoints hold
        level, raw.isolation_level = raw.isolation_level, None
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    world = World(conn)

    def note_write(_conn, _cursor, statement, *_rest):
        match = _WRITE.match(statement)
        if match:
            world.written.add((match.group(1)[0].upper(), match.group(2)))
            if _RequestSession.current is not None:
                _RequestSession.current.info["wrote"] = True

    event.listen(conn, "before_cursor_execute", note_write)
    with ExitStack() as stack:
        stack.callback(_forget_settings)
        if sqlite:
            stack.callback(lambda: setattr(raw, "isolation_level", level))
        stack.callback(conn.close)
        stack.callback(outer.rollback)
        stack.callback(event.remove, conn, "before_cursor_execute", note_write)
        stack.enter_context(_RequestSession.installed(conn))
        stack.enter_context(patch.object(SQLAlchemy, "engine", _BoundEngine(engine, conn)))
        stack.enter_context(_no_side_threads())
        stack.enter_context(_no_services(world))
        _empty(conn)
        yield world


@contextmanager
def _no_side_threads():
    """The audit log and the last-active time write on connections of their own."""
    with patch("src.services.audit._queue", queue.Queue()), \
            patch("src.services.audit._ensure_writer"), \
            patch("src.services.audit._write_batch"), \
            patch("src.services.last_active.record_activity", return_value=False):
        yield


def _wave():
    """Half a second of a tone, which ffprobe reads as audio."""
    import math
    import struct
    import wave
    buffer = BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"".join(struct.pack("<h", int(9000 * math.sin(i / 3))) for i in range(4000)))
    return buffer.getvalue()


WAV = _wave()


def _model_answer(request):
    """The answer of the text, transcription or embedding API to an httpx request."""
    path = request.url.path
    if path.endswith("/chat/completions"):
        text = json.dumps({"SPEAKER_00": "Ann", "title": "New title"})
        base = {"id": "c", "created": 0, "model": "m"}
        if json.loads(request.content).get("stream"):
            chunk = {**base, "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": {"content": "Hello."}, "finish_reason": "stop"}]}
            return "model", httpx.Response(200, request=request, headers={"content-type": "text/event-stream"},
                                           content=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode())
        return "model", httpx.Response(200, request=request, json={
            **base, "object": "chat.completion", "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}]})
    if path.endswith("/transcriptions"):
        return "transcription", httpx.Response(200, request=request, json={"text": "Hello there."})
    return "model" if path.endswith("/embeddings") else "http", httpx.Response(200, request=request, json={"data": []})


@contextmanager
def _no_services(world):
    """Nothing leaves the process; each call is noted in world.calls."""
    def called(name, result=None):
        def answer(*args, **kwargs):
            world.calls.append(name)
            return result(*args, **kwargs) if callable(result) else result
        return answer

    def send(self, request, **kwargs):
        name, response = _model_answer(request)
        world.calls.append(name)
        return response

    def http(self, method, url, **kwargs):
        response = requests.Response()
        response.status_code, response.url = 200, url
        response._content = b'{"id": 1, "native_meeting_id": "123456789", "platform": "zoom", "status": "requested"}'
        return response

    handle, path = tempfile.mkstemp(suffix=".wav")
    os.write(handle, WAV)
    os.close(handle)

    @contextmanager
    def materialize(self, locator):
        copy = path + ".copy.wav"
        shutil.copyfile(path, copy)
        yield MaterializedFile(copy)

    def stored(self, _source, key, **kwargs):
        if kwargs.get("delete_source") and isinstance(_source, str) and os.path.exists(_source):
            os.unlink(_source)
        return StoredObject(f"local://{key}", key, size=len(WAV))

    from flask import redirect
    oauth = MagicMock()
    oauth.sso.authorize_redirect.side_effect = lambda *a, **k: redirect("https://sso.example.com/authorize")
    claims = {"sub": "new-subject", "email": "sso@local.test", "email_verified": True, "name": "New"}
    with ExitStack() as stack:
        stack.callback(os.unlink, path)
        for target, replacement in {
                "httpx.Client.send": send,
                "requests.sessions.Session.request": called("http", http),
                "smtplib.SMTP": called("mail", MagicMock),
                "src.services.storage.service.StorageService.exists": lambda self, locator: True,
                "src.services.storage.service.StorageService.delete": called("storage_delete", True),
                "src.services.storage.service.StorageService.save_fileobj": called("storage_save", stored),
                "src.services.storage.service.StorageService.upload_local_file": called("storage_save", stored),
                "src.services.storage.service.StorageService.materialize": materialize,
                "src.services.storage.service.StorageService.get_audio_delivery":
                    lambda self, *a, **k: AudioDeliveryResult("local_file", mimetype="audio/wav", local_path=path),
                "src.services.embeddings.generate_embeddings":
                    lambda texts, *a, **k: [numpy.ones(4, dtype=numpy.float32) for _ in texts],
                "src.services.embeddings.get_embedding_model":
                    lambda: MagicMock(encode=lambda texts: numpy.ones((len(texts), 4), dtype=numpy.float32)),
                "src.services.job_queue.FairJobQueue.start": lambda self: None,
                "src.file_monitor.start_file_monitor": lambda *a, **k: None,
                "src.file_monitor.stop_file_monitor": lambda *a, **k: None,
                "src.api.auth.get_sso_client": lambda: oauth,
                "src.api.auth.resolve_userinfo": lambda *a: claims,
        }.items():
            stack.enter_context(patch(target, replacement))
        yield


# --- the rows of one user -------------------------------------------------------------------------

FIRST_ID = 70_001
_next_id = itertools.count(FIRST_ID)


def new_row(model, **fields):
    """A row with an id that no other row of any table has, so an answer that names it is recognized."""
    key = model.__table__.primary_key.columns.values()[0]
    if len(model.__table__.primary_key) == 1 and isinstance(key.type, db.Integer):
        fields.setdefault("id", next(_next_id))
    row = model(**fields)
    db.session.add(row)
    db.session.flush()
    return row


def estate(user_id, prefix, target):
    """{placeholder: id} of one row of every kind that belongs to the user; target receives a share."""
    now = datetime.utcnow()
    n = secrets.token_hex(4)

    add = new_row
    folder = add(models.Folder, name=f"{prefix}-folder-{n}", user_id=user_id)
    tag = add(models.Tag, name=f"{prefix}-tag-{n}", user_id=user_id)
    tag2 = add(models.Tag, name=f"{prefix}-tag2-{n}", user_id=user_id)
    common = dict(user_id=user_id, original_filename="a.wav", audio_path=f"local://{prefix}.wav", mime_type="audio/wav",
                  notes=f"{prefix}-notes", participants="Ann", transcription=json.dumps(SEGMENTS),
                  summary="The budget.", completed_at=now, audio_duration_seconds=2.0)
    recording = add(models.Recording, title=f"{prefix} budget", status="COMPLETED", folder_id=folder.id, **common)
    second = add(models.Recording, title=f"{prefix} second", status="COMPLETED", **common)
    third = add(models.Recording, title=f"{prefix} third", status="COMPLETED", **common)
    stuck = add(models.Recording, title=f"{prefix} stuck", status="PROCESSING", **common)
    failed = add(models.Recording, title=f"{prefix} failed", status="FAILED", **common)
    busy = add(models.Recording, title=f"{prefix} busy", status="SUMMARIZING", **common)
    speaker = add(models.Speaker, name=f"{prefix} Ann {n}", user_id=user_id)
    speaker2 = add(models.Speaker, name=f"{prefix} Ben {n}", user_id=user_id)
    ids = dict(user=user_id, folder=folder.id, tag=tag.id, tag2=tag2.id, recording=recording.id,
               recording2=second.id, recording3=third.id, stuck=stuck.id, failed=failed.id, speaker=speaker.id, speaker2=speaker2.id,
               speaker_name=speaker.name)
    db.session.add(models.RecordingTag(recording_id=recording.id, tag_id=tag2.id, order=1, applied_by_owner=True))
    ids["snippet"] = add(models.SpeakerSnippet, speaker_id=speaker.id, recording_id=recording.id, segment_index=0,
                         text_snippet="Hello there.").id
    ids["event"] = add(models.Event, recording_id=recording.id, title="Review", start_datetime=now).id
    ids["ext_ref"] = add(models.RecordingExternalRef, recording_id=recording.id, user_id=user_id, system="crm",
                         kind="deal", ref=f"{prefix}-1").id
    ids["attachment"] = add(models.RecordingAttachment, recording_id=recording.id, filename="a.txt", file_size=3,
                            locator=f"local://{prefix}-a.txt").id
    ids["share"] = add(models.Share, recording_id=recording.id, user_id=user_id, public_id=f"{prefix}pub{n}",
                       share_attachments=True).id
    ids["public_id"] = f"{prefix}pub{n}"
    ids["transcript_template"] = add(models.TranscriptTemplate, user_id=user_id, name="t", template="{{text}}").id
    ids["prompt_template"] = add(models.InitialPromptTemplate, user_id=user_id, name="t", template="Names").id
    ids["export_template"] = add(models.ExportTemplate, user_id=user_id, name="t", template="{{title}}").id
    ids["naming_template"] = add(models.NamingTemplate, user_id=user_id, name="t", template="{{ai_title}}").id
    webhook = add(models.Webhook, user_id=user_id, name="w", url="https://example.com/x", secret=f"{prefix}-hooksecret",
                  enabled=True, events=json.dumps([]))
    ids["webhook"] = webhook.id
    ids["delivery"] = add(models.WebhookDelivery, webhook_id=webhook.id, event_type="recording.updated",
                          event_id=f"evt-{prefix}-{n}", payload=json.dumps({"id": "x", "data": {}}),
                          status="failed").id
    ids["token"] = add(models.APIToken, user_id=user_id, token_hash=hash_token(f"{prefix}-{n}"), name="spare",
                       last_used_at=now).id
    ids["inquire_session"] = add(models.InquireSession, user_id=user_id, session_name="s").id
    for key, status, on in (("job_failed", "failed", failed), ("job_done", "completed", recording),
                            ("job_queued", "queued", busy)):
        ids[key] = add(models.ProcessingJob, user_id=user_id, job_type="summarize", status=status, params="{}",
                       recording_id=on.id, completed_at=None if status == "queued" else now).id
    ids["job_waiting"] = add(models.ProcessingJob, user_id=user_id, job_type="transcribe", status="queued", params="{}",
                             recording_id=busy.id, retry_count=1, retry_after_at=now + timedelta(hours=1)).id
    ids["notification"] = add(models.Notification, user_id=user_id, kind="test", message_key="k",
                              dedupe_key=f"{prefix}-{n}").id
    ids["bot"] = add(models.MeetingBot, user_id=user_id, provider="vexa", platform="zoom", bot_name="b",
                     provider_handle=json.dumps({"id": user_id, "platform": "zoom", "native": "123456789"}), state="in_meeting", meeting_url="https://zoom.us/j/123456789").id
    add(models.MeetingBotRequest, bot_id=ids["bot"], user_id=user_id)
    ids["bot_question"] = add(models.MeetingBotRequest, bot_id=ids["bot"], user_id=target, status="asked").id
    add(models.CalendarConnection, user_id=user_id, account_email=f"{prefix}@local.test", refresh_token="x",
        access_token="x")
    ids["meeting"] = add(models.CalendarMeeting, user_id=user_id, event_id=f"{prefix}e", series_key=f"{prefix}s",
                         start_at=now + timedelta(days=1), last_seen_at=now, platform="zoom").id
    add(models.CalendarSeries, user_id=user_id, series_key=f"{prefix}s", not_admitted_count=3, paused_at=now)
    ids["push_endpoint"] = f"https://push.example.com/{prefix}{n}"
    add(models.PushSubscription, user_id=user_id, endpoint=ids["push_endpoint"], p256dh_key="k", auth_key="a")
    ids["voice_sample"] = add(models.SpeakerVoiceSample, user_id=user_id, speaker_id=speaker.id,
                              recording_id=recording.id, embedding=b"\0" * 16, dimension=4).id
    add(models.TranscriptChunk, recording_id=recording.id, user_id=user_id, chunk_index=0, content="Hello there.")
    ids["session"] = add(models.RecordingSession, user_id=user_id, chunk_count=1, bytes_received=len(WAV)).id
    ids["sliced"] = add(models.RecordingSession, user_id=user_id, kind="sliced_upload", upload_filename="a.wav",
                        upload_total_bytes=len(WAV), chunk_count=1, bytes_received=len(WAV)).id
    ids["version"] = add(models.TextVersion, recording_id=recording.id, field="notes", reason="edit", user_id=user_id,
                         size=9, data=zlib.compress(b"Before")).id
    ids["live_text"] = add(models.LiveText, user_id=user_id, piece_count=1).id
    add(models.LiveTextSegment, live_text_id=ids["live_text"], piece=1, start_ms=0, end_ms=1000, text="Hello there.")
    ids["join"] = f"join{prefix}{n}"
    add(models.UploadJoinPart, user_id=user_id, group_id=ids["join"], part_index=0, part_count=2,
        audio_path="local://part.wav")
    chat = add(models.AmbroseChat, user_id=user_id, kind="recording", recording_id=recording.id,
               title=f"{prefix} chat", title_source="user")
    ids["chat"] = chat.id
    ids["chat_message"] = add(models.AmbroseChatMessage, chat_id=chat.id, seq=1, role="assistant",
                              content="Earlier answer.", status="complete").id
    ids["target"] = target
    ids["internal_share"] = add(models.InternalShare, recording_id=second.id, owner_id=user_id,
                                shared_with_user_id=target, can_edit=False, can_reshare=False).id
    group = add(models.Group, name=f"{prefix}-group-{n}")
    ids["group"] = group.id
    add(models.GroupMembership, group_id=group.id, user_id=user_id, role="admin")
    add(models.GroupMembership, group_id=group.id, user_id=target, role="member")
    ids["group_tag"] = add(models.Tag, name=f"{prefix}-team-{n}", user_id=user_id, group_id=group.id,
                           auto_share_on_apply=True, share_with_group_lead=True).id
    ids["group_folder"] = add(models.Folder, name=f"{prefix}-team-{n}", user_id=user_id, group_id=group.id,
                              auto_share_on_apply=True, share_with_group_lead=True).id
    db.session.commit()
    return ids


# --- the people --------------------------------------------------------------------------------------

SETTINGS = {"enable_internal_sharing": "true", "enable_public_sharing": "true", "enable_folders": "true",
            "enable_attachments": "true", "enable_live_text": "true", "enable_version_history": "true", "allow_public_attachments": "true", "enable_voice_identify": "true",
            "enable_incognito_mode": "true", "meeting_calendar_enabled": "true", "user_search_scope": "groups",
            "permission_create_groups": "selected", "enable_email_verification": "true",
            "enable_persistent_chats": "true"}

# Features that are read from the environment
ENVIRONMENT = {"ENABLE_INQUIRE_MODE": "true", "MEETING_BOT_PROVIDER": "vexa", "MEETING_BOT_API_URL": "http://bots.test",
               "MEETING_BOT_API_KEY": "k", "MEETING_BOT_WEBHOOK_SECRET": "bot-secret",
               "MS_CALENDAR_TENANT_ID": "t", "MS_CALENDAR_CLIENT_ID": "c", "MS_CALENDAR_CLIENT_SECRET": "s",
               "MS_CALENDAR_REDIRECT_URI": "https://speakr.example.com/calendar/microsoft/callback",
               "ENABLE_SSO": "true", "SSO_CLIENT_ID": "c", "SSO_CLIENT_SECRET": "s",
               "SSO_REDIRECT_URI": "https://speakr.example.com/auth/sso/callback",
               "SSO_DISCOVERY_URL": "https://sso.example.com/.well-known/openid-configuration",
               "SMTP_HOST": "mail.test", "SMTP_USERNAME": "u", "SMTP_PASSWORD": "p",
               "APP_BASE_URL": "https://speakr.example.com"}
CONSTANTS = {"src.api.inquire.ENABLE_INQUIRE_MODE": True, "src.api.recordings.ENABLE_INQUIRE_MODE": True,
             "src.api.chats.ENABLE_INQUIRE_MODE": True,
             "src.file_exporter.ENABLE_AUTO_EXPORT": True, "src.api.tokens.API_MAX_TOKENS_PER_USER": 0,
             "src.auth.sso_access_tokens.SSO_API_EXCHANGE_CLIENTS": "app",
             "src.auth.sso_access_tokens.SSO_API_ALLOWED_CLIENTS": "app",
             "src.auth.sso_access_tokens.SSO_API_SCOPES": "read upload"}

SCOPES = ("read", "write", "share", "account", "upload", "process", "delete", "webhooks", "voice")
RECIPIENTS = ("viewer", "editor", "resharer", "gadmin", "member")
SSO_SCOPES = frozenset({"read", "upload"})
VERIFIER = "v" * 50
NATIVE_REDIRECT = "io.github.murtazanasir.speakr:/oauth2redirect"


def _people(world):
    """The owner and everybody else, each with rows of their own, and the callers."""
    for key, value in SETTINGS.items():
        models.SystemSetting.set_setting(key, value, setting_type="boolean" if value == "true" else "string")
    password = bcrypt.generate_password_hash(PASSWORD).decode()
    names = ("owner", "stranger", *RECIPIENTS, "admin", "target", "newcomer")
    users = {}
    for name in names:
        users[name] = new_row(models.User, username=name, email=f"{name}@local.test", password=password,
                                  is_admin=name == "admin", can_use_meeting_bot=True, can_use_voice_identify=True,
                                  sso_provider="SSO", sso_subject=f"subject-of-{name}", email_verified=True)
        users[name] = users[name].id
    world.users = users
    for name in ("owner", "stranger", *RECIPIENTS, "admin"):
        world.estates[name] = estate(users[name], name, users["target"])
        world.estates[name].update(username=name, email=f"{name}@local.test", newcomer="newcomer", password=PASSWORD)
    own = world.estates["owner"]
    db.session.get(models.Group, own["group"]).created_by = users["owner"]
    db.session.add(models.PermissionGrant(permission="create_groups", user_id=users["owner"]))
    db.session.add_all([models.GroupMembership(group_id=own["group"], user_id=users["gadmin"], role="admin"),
                        models.GroupMembership(group_id=own["group"], user_id=users["member"], role="member"),
                        models.RecordingTag(recording_id=own["recording"], tag_id=own["group_tag"], order=2,
                                            applied_by_owner=True)])
    for name, source, can_edit, can_reshare in (("viewer", "manual", False, False), ("editor", "manual", True, False),
                                                ("resharer", "manual", False, True), ("member", "group_tag", False, False),
                                                ("gadmin", "group_tag", True, False)):
        db.session.add(models.InternalShare(
            recording_id=own["recording"], owner_id=users["owner"], shared_with_user_id=users[name],
            can_edit=can_edit, can_reshare=can_reshare, source_type=source,
            source_tag_id=own["group_tag"] if source == "group_tag" else None))
        db.session.add(models.SharedRecordingState(recording_id=own["recording"], user_id=users[name]))

    from src.services import asr_config, llm_config
    from src.services.email import generate_password_reset_token, generate_verification_token
    model = llm_config.create_model({"label": "Spare", "base_url": "https://llm.example.com/v1", "model_name": "m"})
    own["llm_model"] = world.estates["admin"]["llm_model"] = model.model["id"]
    profile = asr_config.create_profile({"label": "Spare", "connector": "openai_whisper",
                                         "config": {"api_key": "k", "model": "whisper-1"}})
    own["asr_profile"] = world.estates["admin"]["asr_profile"] = getattr(profile, "profile", profile)["id"]
    # The links that were sent by mail to the owner
    own["reset_token"] = generate_password_reset_token(users["owner"])
    owner = db.session.get(models.User, users["owner"])
    owner.password_reset_token = hash_token(own["reset_token"])
    own["verify_token"] = generate_verification_token(users["owner"])
    owner.email_verification_token, owner.email_verified = hash_token(own["verify_token"]), False

    def token(name, scopes=None, **fields):
        plain = f"tok-{secrets.token_urlsafe(16)}"
        db.session.add(models.APIToken(user_id=users[name], token_hash=hash_token(plain), name="caller",
                                       last_used_at=datetime.utcnow() + timedelta(hours=1),
                                       scopes=None if scopes is None else json.dumps(sorted(scopes)), **fields))
        return plain

    soon = datetime.utcnow() + timedelta(days=5)
    callers = [Caller("anonymous", cookie=session_cookie()),
               Caller("owner session", users["owner"], cookie=session_cookie(str(users["owner"]))),
               Caller("owner full token", users["owner"], token("owner")),
               Caller("owner expiring token", users["owner"], token("owner", expires_at=soon), expires=soon),
               Caller("owner exchanged token", users["owner"], token("owner", SSO_SCOPES, sso_client_id="app"),
                      scopes=SSO_SCOPES),
               Caller("owner SSO token", users["owner"], "sso.of.owner", scopes=SSO_SCOPES),
               Caller("admin session", users["admin"], cookie=session_cookie(str(users["admin"]))),
               Caller("admin token", users["admin"], token("admin")),
               Caller("stranger session", users["stranger"], cookie=session_cookie(str(users["stranger"]))),
               Caller("stranger", users["stranger"], token("stranger")),
               Caller("expired token", None, token("owner", expires_at=datetime.utcnow() - timedelta(days=1))),
               Caller("revoked token", None, token("owner", revoked=True)),
               Caller("ended session", None, cookie=session_cookie(f"{users['owner']}:7"))]
    callers += [Caller(f"owner {scope} token", users["owner"], token("owner", {scope}), scopes=frozenset({scope}))
                for scope in SCOPES]
    callers += [Caller("owner every-scope token", users["owner"], token("owner", SCOPES), scopes=frozenset(SCOPES)),
                Caller("owner delete and write token", users["owner"], token("owner", {"delete", "write"}),
                       scopes=frozenset({"delete", "write"}))]
    callers += [Caller(name, users[name], token(name)) for name in RECIPIENTS]
    db.session.commit()
    world.callers = {caller.name: caller for caller in callers}


@contextmanager
def open_people():
    """open_world() with the people, every feature turned on, and CSRF checks on."""
    from src.auth import sso_access_tokens
    from src.utils import token_auth

    def sso_token():
        from flask import request
        if request.headers.get("Authorization") != "Bearer sso.of.owner":
            return None
        user = db.session.get(models.User, world.users["owner"])
        return sso_access_tokens.SSOAccessToken(user, "app", SSO_SCOPES, {
            "sub": user.sso_subject, "exp": (datetime.now() + timedelta(minutes=5)).timestamp()})

    folder = tempfile.mkdtemp(prefix="speakr_routes_")
    exports = os.path.join(folder, "exports")
    with ExitStack() as stack:
        stack.callback(shutil.rmtree, folder, True)
        stack.enter_context(patch.dict(os.environ, ENVIRONMENT))
        stack.enter_context(patch("src.file_exporter.AUTO_EXPORT_DIR", exports))
        stack.enter_context(patch.dict(app.config, WTF_CSRF_ENABLED=True, UPLOAD_FOLDER=folder))
        for name, value in CONSTANTS.items():
            stack.enter_context(patch(name, value, create=True))
        stack.enter_context(patch.object(token_auth, "sso_token_from_request", sso_token))
        world = stack.enter_context(open_world())
        world.folder = folder
        with app.app_context():
            _people(world)
        world.remember()
        # Thousands of requests: the objects of the application are not looked at again
        gc.collect()
        gc.freeze()
        stack.callback(gc.unfreeze)
        yield world
