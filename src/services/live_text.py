"""Live text: a draft transcript while a recording runs.

A piece is a WAV file of a few seconds, cut by the recorder at a pause. The
piece is transcribed in the request that brings it, outside the job queue, so
it does not wait behind recordings. At most MAX_ACTIVE_PIECES pieces are
transcribed at once in each worker process; a further one is refused after a
short wait and sent again by the recorder.

The recording itself never depends on any of this.
"""

import io
import logging
import threading
import wave
from datetime import datetime, timedelta

from src.database import db
from src.models.live_text import LiveText, LiveTextSegment
from src.utils import system_settings
from src.utils.error_text import describe_error

logger = logging.getLogger(__name__)

MAX_PIECE_SECONDS = 35
SAMPLE_RATE = 16000
MAX_PIECE_BYTES = (MAX_PIECE_SECONDS + 1) * SAMPLE_RATE * 2
MAX_START_MS = 24 * 3600 * 1000
MAX_ACTIVE_PIECES = 2
WAIT_FOR_SLOT_SECONDS = 5
# A recorder without a request for this long is taken as closed.
IDLE_MINUTES = 10
# A user can have this many running at once (two browsers, for example).
MAX_RUNNING_PER_USER = 3
KEEP_HOURS = 24

_slots = threading.BoundedSemaphore(MAX_ACTIVE_PIECES)


class PieceError(Exception):
    """A piece that is not a short mono 16 kHz WAV file."""


class ServiceBusy(Exception):
    """All places for live pieces are taken."""


def enabled():
    """The enable_live_text setting, unless recording in the browser is off."""
    return bool(system_settings.get('enable_live_text')) and not system_settings.get('disable_browser_recording')


def running_condition(now=None):
    now = now or datetime.utcnow()
    return db.and_(LiveText.ended_at.is_(None), LiveText.last_seen_at >= now - timedelta(minutes=IDLE_MINUTES))


def owned(user, live_id):
    """The live text of this user with this id, or None."""
    return LiveText.query.filter_by(id=live_id, user_id=user.id).first()


def running_of(user):
    return (LiveText.query.filter(LiveText.user_id == user.id, running_condition())
            .order_by(LiveText.created_at.desc(), LiveText.id).all())


def start(user, language=None):
    """A new live text, or None when the user has too many running."""
    if len(running_of(user)) >= MAX_RUNNING_PER_USER:
        return None
    live = LiveText(user_id=user.id, language=language)
    db.session.add(live)
    db.session.commit()
    return live


def read_piece(data):
    """The length of a piece in seconds. Raises PieceError."""
    try:
        with wave.open(io.BytesIO(data)) as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, SAMPLE_RATE):
                raise PieceError('not mono 16-bit 16 kHz')
            seconds = wav.getnframes() / SAMPLE_RATE
            # The header can name more frames than the file has.
            if len(wav.readframes(wav.getnframes())) != wav.getnframes() * 2:
                raise PieceError('cut short')
    except (wave.Error, EOFError) as e:
        raise PieceError(str(e)) from e
    if not 0 < seconds <= MAX_PIECE_SECONDS:
        raise PieceError('length')
    return seconds


def segments_of(live, piece=None, after=0):
    query = LiveTextSegment.query.filter(LiveTextSegment.live_text_id == live.id, LiveTextSegment.id > after)
    if piece is not None:
        query = query.filter(LiveTextSegment.piece == piece)
    return query.order_by(LiveTextSegment.id)


def add_piece(live, number, data, seconds, start_ms, language=None):
    """Transcribe one piece and store its text. Returns the new segments.

    Raises ServiceBusy, or the error of the connector. No database
    connection is held while the service works on the piece.
    """
    from src.services import asr_config, budget
    from src.services.transcription import TranscriptionRequest
    from src.services.transcription.exceptions import TranscriptionNotConfigured

    live_id, user_id = live.id, live.user_id
    language = language or live.language
    budget.enforce_budget(user_id, budget.TRANSCRIPTION)
    connector, model = asr_config.resolve_default()
    if connector is None:
        raise TranscriptionNotConfigured()
    saved_default = asr_config.default_profile_id() is not None
    db.session.commit()

    if not _slots.acquire(timeout=WAIT_FOR_SLOT_SECONDS):
        raise ServiceBusy()
    try:
        response = connector.transcribe(TranscriptionRequest(
            audio_file=io.BytesIO(data), filename='live.wav', mime_type='audio/wav', language=language,
            diarize=False, model=(model or None) if saved_default else None, live=True))
    finally:
        _slots.release()

    length_ms = round(seconds * 1000)
    rows = [LiveTextSegment(live_text_id=live_id, piece=number, start_ms=start_ms + begin,
                            end_ms=start_ms + end, text=text)
            for begin, end, text in _texts(response, length_ms)]
    # The recording can be discarded while the service works on the piece.
    # The number is claimed in the same statement, so a piece sent twice at
    # the same time is stored once.
    claimed = LiveText.query.filter(LiveText.id == live_id, LiveText.piece_count < number).update(
        {'piece_count': number, 'last_seen_at': datetime.utcnow()}, synchronize_session=False)
    if claimed:
        db.session.add_all(rows)
    db.session.commit()
    _count_usage(user_id, connector, model, seconds)
    return rows if claimed else None


def _texts(response, length_ms):
    """(start, end, text) in milliseconds within the piece, in order."""
    found = []
    for segment in getattr(response, 'segments', None) or []:
        text = (getattr(segment, 'text', None) or '').strip()
        if not text:
            continue
        begin, end = getattr(segment, 'start_time', None), getattr(segment, 'end_time', None)
        begin = min(max(round((begin or 0) * 1000), 0), length_ms)
        end = length_ms if end is None else min(max(round(end * 1000), begin), length_ms)
        found.append((begin, end, text))
    if not found:
        text = (getattr(response, 'text', None) or '').strip()
        if text:
            found = [(0, length_ms, text)]
    return found


def _count_usage(user_id, connector, model, seconds):
    from src.services.transcription_tracking import transcription_tracker
    name = getattr(connector, 'PROVIDER_NAME', None) or type(connector).__name__
    transcription_tracker.record_usage(user_id=user_id, connector_type=name,
                                       audio_duration_seconds=round(seconds),
                                       model_name=model or getattr(connector, 'model', None) or name)


def remove(live):
    db.session.delete(live)
    db.session.commit()


def cleanup(now=None):
    """Remove every live text without a request for KEEP_HOURS. Returns the number."""
    before = (now or datetime.utcnow()) - timedelta(hours=KEEP_HOURS)
    old = LiveText.query.filter(LiveText.last_seen_at < before).all()
    for live in old:
        db.session.delete(live)
    db.session.commit()
    return len(old)


def failure_code(error):
    """The error code of a piece that could not be transcribed. The text of
    the service can quote the sound, so only the kind of error is logged."""
    from src.services.budget import TranscriptionBudgetExceeded
    if isinstance(error, TranscriptionBudgetExceeded):
        return 'live_text_budget_used'
    logger.warning(f"Live text piece failed: {describe_error(error)}")
    return 'live_text_failed'
