"""Live text: a draft transcript while a recording runs.

A piece is a WAV file of a few seconds, cut by the recorder at a pause. The
piece is transcribed in the request that brings it, outside the job queue, so
it does not wait behind recordings. One piece of a user is transcribed at a
time, and at most MAX_ACTIVE_PIECES pieces in each worker process. A further
one is refused and sent again by the recorder.

The recording itself never depends on any of this.
"""

import copy
import io
import json
import logging
import math
import threading
import wave
from datetime import datetime, timedelta
from types import SimpleNamespace

from flask import current_app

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
# So many more wait for a place. The request of a waiting piece holds a thread
# of the web server, so the others are refused at once.
MAX_WAITING_PIECES = 2
WAIT_FOR_SLOT_SECONDS = 5
# With any service, a piece is given up after this time. The request to the
# service cannot be stopped; further pieces are refused while MAX_GIVEN_UP of
# these requests are still open.
PIECE_TIMEOUT_SECONDS = 60
MAX_GIVEN_UP = 4
# A piece of the user that is at work blocks the next one for at most this
# time, for the case that the server is stopped meanwhile.
BUSY_SECONDS = WAIT_FOR_SLOT_SECONDS + PIECE_TIMEOUT_SECONDS + 10
POLL_SECONDS = 2
# A voice with less speech in a piece gets no label.
MIN_VOICE_SECONDS = 3
MAX_VOICES = 30
# Voices of two pieces that are at least this similar are one person. In
# meetings with a known transcript, two pieces of 8 to 16 seconds had a
# similarity of 0.5 to 0.8 for one person, and mostly below 0.3 for two. The
# limit for the long chunks of a file (0.70) gave one person many labels.
SAME_VOICE_SIMILARITY = 0.45
CLEAR_LANGUAGE_SECONDS = 40
# A recorder without a request for this long is taken as closed.
IDLE_MINUTES = 10
# A user can have this many running at once (two browsers, for example).
MAX_RUNNING_PER_USER = 3
KEEP_HOURS = 24

_slots = threading.BoundedSemaphore(MAX_ACTIVE_PIECES)
_places = threading.BoundedSemaphore(MAX_ACTIVE_PIECES + MAX_WAITING_PIECES)
_given_up = set()


class PieceError(Exception):
    """A piece that is not a short mono 16 kHz WAV file."""


class PieceTimeout(Exception):
    """The service did not answer within PIECE_TIMEOUT_SECONDS."""


class ServiceBusy(Exception):
    """All places for live pieces are taken, or a piece of the user is at work."""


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


def start(user, options=None, tags=None, folder=None):
    """A new live text, or None when the user has too many running.

    options, tags and folder are those chosen for the recording so far. The
    language, the model and the hints are resolved as for its transcription."""
    from src.services.transcription_defaults import resolve_transcription_params
    from src.utils.language import normalize_language_code
    if len(running_of(user)) >= MAX_RUNNING_PER_USER:
        return None
    params = resolve_transcription_params(None, options, tags=tags, folder=folder, owner=user)
    live = LiveText(user_id=user.id, language=normalize_language_code(params['language']),
                    hotwords=params['hotwords'], initial_prompt=params['initial_prompt'],
                    transcription_model=params['transcription_model'])
    db.session.add(live)
    db.session.commit()
    return live


def read_piece(data):
    """(WAV file, seconds) of a piece. Raises PieceError.

    The file is written again from the sound that was checked. In a file with
    two format headers, another program can find hours of sound."""
    try:
        with wave.open(io.BytesIO(data)) as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, SAMPLE_RATE):
                raise PieceError('not mono 16-bit 16 kHz')
            seconds = wav.getnframes() / SAMPLE_RATE
            # The header can name more frames than the file has.
            frames = wav.readframes(wav.getnframes())
            if len(frames) != wav.getnframes() * 2:
                raise PieceError('cut short')
    except (wave.Error, EOFError) as e:
        raise PieceError(str(e)) from e
    if not 0 < seconds <= MAX_PIECE_SECONDS:
        raise PieceError('length')
    out = io.BytesIO()
    with wave.open(out, 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(frames)
    return out.getvalue(), seconds


def segments_of(live, piece=None, after=0):
    query = LiveTextSegment.query.filter(LiveTextSegment.live_text_id == live.id, LiveTextSegment.id > after)
    if piece is not None:
        query = query.filter(LiveTextSegment.piece == piece)
    return query.order_by(LiveTextSegment.id)


def add_piece(live, number, data, seconds, start_ms):
    """Transcribe one piece and store its text. Returns the new segments, or
    None when the piece was stored before or the live text is gone.

    Raises ServiceBusy, PieceTimeout, or the error of the connector. No
    database connection is held while the service works on the piece.
    """
    live_id, user_id = live.id, live.user_id
    if not _claim_user(live_id, user_id):
        raise ServiceBusy()
    try:
        return _add_piece(live_id, number, data, seconds, start_ms)
    finally:
        db.session.rollback()
        LiveText.query.filter(LiveText.id == live_id).update({'busy_until': None}, synchronize_session=False)
        db.session.commit()


def _claim_user(live_id, user_id):
    """Whether no other piece of the user is at work, in any worker process.
    Each request writes its own claim first and then looks for others, so of
    two at the same moment at most one goes on."""
    now = datetime.utcnow()
    mine = LiveText.query.filter(LiveText.id == live_id, db.or_(
        LiveText.busy_until.is_(None), LiveText.busy_until < now)).update(
        {'busy_until': now + timedelta(seconds=BUSY_SECONDS)}, synchronize_session=False)
    db.session.commit()
    if not mine:
        return False
    if LiveText.query.filter(LiveText.user_id == user_id, LiveText.id != live_id, LiveText.busy_until >= now).first():
        LiveText.query.filter(LiveText.id == live_id).update({'busy_until': None}, synchronize_session=False)
        db.session.commit()
        return False
    return True


def _add_piece(live_id, number, data, seconds, start_ms):
    from src.services import asr_config, budget, live_transcript
    from src.services.transcription import TranscriptionRequest
    from src.services.transcription.exceptions import TranscriptionNotConfigured
    from src.utils.language import normalize_language_code

    live = LiveText.query.filter_by(id=live_id).first()
    if live is None:
        return None
    user_id, language, hotwords, prompt = live.user_id, live.language, live.hotwords, live.initial_prompt
    kept = live_transcript.enabled()
    budget.enforce_budget(user_id, budget.TRANSCRIPTION)
    # As the worker chooses it for the recording.
    from src.tasks.processing import _resolve_transcription_connector
    connector, model = _resolve_transcription_connector(live.transcription_model)
    if connector is None:
        connector = asr_config.resolve_default()[0]
    if connector is None:
        raise TranscriptionNotConfigured()
    with_speakers = has_voices(connector)
    key = live_transcript.settings_key(connector, model, language, hotwords, prompt)
    # A short piece can be taken for another language, so a transcript gets
    # the language of the pieces before as soon as that one is clear.
    sent_language = language or (clear_language(json.loads(live.covered or '{}')) if kept else None)
    db.session.commit()

    try:
        response = _transcribe(connector, TranscriptionRequest(
            audio_file=io.BytesIO(data), filename='live.wav', mime_type='audio/wav', language=sent_language,
            hotwords=hotwords, prompt=prompt, diarize=with_speakers, model=model or None, live=True,
            word_times=kept))
    except PieceTimeout:
        # The service has the sound and can charge for it.
        _count_usage(user_id, connector, model, seconds)
        raise
    _count_usage(user_id, connector, model, seconds)

    # Before the claim: the comparison with the voice profiles takes a while,
    # and the claim locks the database for others (SQLite).
    labels, voices = _label_voices(live_id, response) if with_speakers else ({}, {})

    # The recording can be discarded while the service works on the piece.
    # The number is claimed in one statement, so a piece sent twice at the
    # same time is stored once.
    claimed = LiveText.query.filter(LiveText.id == live_id, LiveText.piece_count < number).update(
        {'piece_count': number, 'last_seen_at': datetime.utcnow(), **voices}, synchronize_session=False)
    rows = []
    if claimed:
        length_ms = round(seconds * 1000)
        words = words_of(response) if kept else {}
        rows = [LiveTextSegment(live_text_id=live_id, piece=number, start_ms=start_ms + begin,
                                end_ms=start_ms + end, speaker=labels.get(speaker), text=text,
                                words=json.dumps([[start_ms + a, start_ms + b, word] for a, b, word in words[index]])
                                if words.get(index) else None)
                for index, begin, end, speaker, text in _texts(response, length_ms)]
        db.session.add_all(rows)
        live = LiveText.query.filter_by(id=live_id).populate_existing().one()
        heard = '' if language else sent_language or normalize_language_code(getattr(response, 'language', None)) or ''
        covered = json.loads(live.covered or '{}')
        covered[heard] = _with_span(covered.get(heard, []), start_ms, start_ms + length_ms)
        live.covered = json.dumps(covered)
        live.settings_key = key if live.settings_key in (None, key) else 'mixed'
    db.session.commit()
    return rows if claimed else None


def has_voices(connector):
    """Whether speakers are told apart in live text. The labels of a service
    start again in every piece, so voice embeddings are needed to give one
    person the same label in all pieces."""
    from src.services.transcription.base import TranscriptionCapability
    return (TranscriptionCapability.SPEAKER_EMBEDDINGS in (getattr(connector, 'CAPABILITIES', None) or ())
            and bool(getattr(connector, 'default_diarize', True)))


def _transcribe(connector, request):
    """The answer of the service, within PIECE_TIMEOUT_SECONDS."""
    for thread in list(_given_up):
        if not thread.is_alive():
            _given_up.discard(thread)
    if len(_given_up) >= MAX_GIVEN_UP or not _places.acquire(blocking=False):
        raise ServiceBusy()
    try:
        if not _slots.acquire(timeout=WAIT_FOR_SLOT_SECONDS):
            raise ServiceBusy()
        try:
            return _ask(connector, request)
        finally:
            _slots.release()
    finally:
        _places.release()


def _ask(connector, request):
    from src.services.transcription.base import answer_limit
    app, result = current_app._get_current_object(), {}
    # A service with submit and poll: asked more often, and not for longer
    # than the piece is waited for.
    connector = copy.copy(connector)
    for name, most in (('poll_timeout', PIECE_TIMEOUT_SECONDS), ('poll_interval', POLL_SECONDS)):
        value = vars(connector).get(name)
        if isinstance(value, (int, float)):
            setattr(connector, name, min(value, most))
    # The client of the OpenAI library waits for minutes and asks again.
    if hasattr(getattr(connector, 'client', None), 'with_options'):
        connector.client = connector.client.with_options(timeout=PIECE_TIMEOUT_SECONDS, max_retries=0)

    def work():
        answer_limit.set(PIECE_TIMEOUT_SECONDS)
        try:
            with app.app_context():
                result['response'] = connector.transcribe(request)
        except Exception as e:
            result['error'] = e

    thread = threading.Thread(target=work, name='live-text-piece', daemon=True)
    thread.start()
    thread.join(PIECE_TIMEOUT_SECONDS)
    if thread.is_alive():
        _given_up.add(thread)
        raise PieceTimeout()
    if 'error' in result:
        raise result['error']
    return result['response']


def _label_voices(live_id, response):
    """({label of the service: label of this live text}, columns to store) for
    the voices of a piece. The columns are the voices heard so far and the
    names of saved voice profiles."""
    from src.services import voice_profiles
    from src.services.speaker_embedding_matcher import apply_auto_speaker_labels

    live = LiveText.query.filter_by(id=live_id).populate_existing().first()
    if live is None:
        return {}, {}
    seconds = voice_profiles.speech_seconds_by_label(getattr(response, 'segments', None)) or {}
    known = json.loads(live.voices) if live.voices else {}
    space = voice_profiles.current_space_id()
    matches, vectors = voice_profiles.match_chunk_voices(
        [label for label, length in seconds.items() if length >= MIN_VOICE_SECONDS],
        getattr(response, 'speaker_embeddings', None), {label: voice['sum'] for label, voice in known.items()},
        # Without a margin: once a person has two labels, both are equally
        # similar, and every further piece would get another one.
        threshold=SAME_VOICE_SIMILARITY, margin=None)
    labels = {}
    for label, vector in vectors.items():
        name = matches.get(label)
        if name is None:
            if len(known) >= MAX_VOICES:
                continue
            name = f'SPEAKER_{len(known):02d}'
        voice = known.setdefault(name, {'seconds': 0, 'sum': [0.0] * len(vector)})
        voice['sum'] = [round(a + float(b) * seconds[label], 5) for a, b in zip(voice['sum'], vector)]
        voice['seconds'] = round(voice['seconds'] + seconds[label], 1)
        labels[label] = name
    columns = {}
    if labels:
        # As for a finished recording, with the user's setting, but earlier.
        names = apply_auto_speaker_labels(SimpleNamespace(
            speaker_embeddings={label: voice['sum'] for label, voice in known.items()},
            speaker_embeddings_space_id=space,
            transcription=json.dumps([{'speaker': label, 'start_time': 0, 'end_time': voice['seconds']}
                                      for label, voice in known.items()])), live.user, live_min_seconds=MIN_VOICE_SECONDS)
        columns = {'voices': json.dumps(known), 'speaker_names': json.dumps(names) if names else None}
    return labels, columns


def names_of(live):
    """{label: name} of the voices that match a saved voice profile."""
    return json.loads(live.speaker_names) if live.speaker_names else {}


def clear_language(covered):
    """The language of at least CLEAR_LANGUAGE_SECONDS and three quarters of the text, or None."""
    seconds = {name: sum(end - start for start, end in spans) / 1000 for name, spans in covered.items()}
    best = max(seconds, key=seconds.get, default='')
    return best if best and seconds[best] >= max(CLEAR_LANGUAGE_SECONDS, 0.75 * sum(seconds.values())) else None


def _with_span(spans, start, end):
    """The spans with one more, those that touch joined."""
    joined = []
    for a, b in sorted([*spans, [start, end]]):
        if joined and a <= joined[-1][1]:
            joined[-1][1] = max(joined[-1][1], b)
        else:
            joined.append([a, b])
    return joined


def words_of(response):
    """{index of the segment: [(start, end, word), ...]} in milliseconds, for a
    service that returns the times of the words. A word without a time gets
    the end of the word before."""
    raw = getattr(response, 'raw_response', None)
    segments = raw.get('segments') if isinstance(raw, dict) else None
    found = {}
    for index, segment in enumerate(segments if isinstance(segments, list) else []):
        words = segment.get('words') if isinstance(segment, dict) else None
        at, items = None, []
        for word in words if isinstance(words, list) else []:
            text = word.get('word') if isinstance(word, dict) else None
            if not isinstance(text, str) or not text.strip():
                continue
            begin, end = (value if isinstance(value, (int, float)) and math.isfinite(value) else None
                          for value in (word.get('start'), word.get('end')))
            begin = next((v for v in (begin, at, segment.get('start')) if isinstance(v, (int, float))), 0)
            at = max(begin, begin if end is None else end)
            items.append((max(round(begin * 1000), 0), max(round(at * 1000), 0), text.strip()))
        if items:
            found[index] = items
    return found


def _texts(response, length_ms):
    """(index, start, end, speaker, text) in milliseconds within the piece, in order."""
    found = []
    for index, segment in enumerate(getattr(response, 'segments', None) or []):
        text = (getattr(segment, 'text', None) or '').strip()
        if not text:
            continue
        begin, end = getattr(segment, 'start_time', None), getattr(segment, 'end_time', None)
        begin = min(max(round((begin or 0) * 1000), 0), length_ms)
        end = length_ms if end is None else min(max(round(end * 1000), begin), length_ms)
        found.append((index, begin, end, getattr(segment, 'speaker', None), text))
    if not found:
        text = (getattr(response, 'text', None) or '').strip()
        if text:
            found = [(None, 0, length_ms, None, text)]
    return found


def _count_usage(user_id, connector, model, seconds):
    from src.services.transcription_tracking import transcription_tracker
    name = getattr(connector, 'PROVIDER_NAME', None) or type(connector).__name__
    transcription_tracker.record_usage(user_id=user_id, connector_type=name,
                                       audio_duration_seconds=math.ceil(seconds),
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


def _clock(seconds):
    return f'{int(seconds) // 3600}:{int(seconds) // 60 % 60:02d}:{int(seconds) % 60:02d}'


def transcript_for_chat(live, notes=None):
    """What the chat reads of a running recording (src/services/recording_chat.py).
    Of a long recording the newest part is kept, within transcript_length_limit."""
    from src.models import SystemSetting
    from src.services.recording_chat import IncognitoTranscript
    names, limit = names_of(live), SystemSetting.get_setting('transcript_length_limit', 30000)
    kept, used = [], 0
    rows = segments_of(live).all()
    for row in reversed(rows):
        speaker = names.get(row.speaker) or (f'Speaker {int(row.speaker[-2:]) + 1}' if row.speaker else None)
        used += len(row.text) + len(speaker or 'Unknown') + 25
        if limit != -1 and used > limit and kept:
            break
        kept.append({'speaker': speaker, 'sentence': row.text,
                     'start_time': row.start_ms / 1000, 'end_time': row.end_ms / 1000})
    kept.reverse()
    about = ['The recording has ended.' if live.ended_at else 'The recording is still running.',
             'The transcript is an automatic draft of what was said so far. Words and speakers can be wrong, and '
             'the last seconds can be missing.']
    if len(kept) < len(rows):
        about.append(f"The part before {_clock(kept[0]['start_time'])} is not included.")
    return IncognitoTranscript(json.dumps(kept) if kept else '', notes=notes, about=about)


def failure_code(error):
    """The error code of a piece that could not be transcribed. The text of
    the service can quote the sound, so only the kind of error is logged."""
    from src.services.budget import TranscriptionBudgetExceeded
    if isinstance(error, TranscriptionBudgetExceeded):
        return 'live_text_budget_used'
    if isinstance(error, PieceTimeout):
        return 'live_text_timeout'
    logger.warning(f"Live text piece failed: {describe_error(error)}")
    return 'live_text_failed'
