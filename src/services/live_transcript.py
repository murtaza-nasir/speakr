"""The live text of a recording as its transcript.

With the live_text_as_transcript setting, a recording that was made with live
text is not transcribed a second time. The worker takes the text of the pieces
(src/services/live_text.py) and transcribes only what is missing in it: sound
that is not covered by any piece, for example after a lost connection or while
the panel was hidden. The missing parts are found in the stored audio, so
nothing the browser reports about them is needed.

Speakers are never taken from the live text: a piece is too short to tell
voices apart. When speaker labels are wanted, the service must be able to
label the speakers of the whole recording without transcribing it. With any
other service the recording is transcribed in full.

from_live_text() returns None whenever the text cannot be used, and the
recording is then transcribed as usual.
"""

import dataclasses
import hashlib
import io
import json
import logging
import wave
from datetime import datetime

import numpy as np

from src.database import db
from src.models.live_text import LiveText, LiveTextSegment
from src.utils import system_settings
from src.utils.error_text import describe_error
from src.utils.ffmpeg_utils import decode_span_to_pcm

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
# As in static/js/modules/utils/live-pieces.js, where the browser cuts pieces:
# 20 ms blocks, and the level from which a block counts as sound.
BLOCK = 320
MIN_LEVEL = 0.0025
MAX_NOISE = 0.004
# Less sound than this in a gap is not speech (the browser's rule is 200 ms).
MIN_GAP_SOUND_MS = 300
# Gaps closer together than this are sent as one.
JOIN_GAPS_MS = 2000
# One request for a gap is at most this long, and ends at a quiet place.
MAX_GAP_SECONDS = 300
LOOK_BACK_SECONDS = 10
# With more than this share missing, the recording is transcribed in full.
MAX_MISSING_SHARE = 0.5
# The clock of the live text and the length of the stored audio may differ by
# this much. A larger difference means that the times cannot be trusted.
MAX_DRIFT_MS = 1500
# The audio is decoded in parts of this length.
DECODE_SECONDS = 600


def enabled():
    from src.services import live_text
    return live_text.enabled() and bool(system_settings.get('live_text_as_transcript'))


def settings_key(connector, model, language, hotwords, prompt):
    """A digest of what decides the words of a transcript. The live text of a
    recording is used only when the recording has the same settings."""
    parts = [getattr(connector, 'PROVIDER_NAME', None) or type(connector).__name__,
             str(getattr(connector, 'base_url', None) or (getattr(connector, 'config', None) or {}).get('base_url') or ''),
             model or getattr(connector, 'model', None) or '', language or '', hotwords or '', prompt or '']
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def attach(recording, live_id, length_ms):
    """Note in the open transaction that this live text is the one of the
    recording. An id that does not fit is ignored: the upload never fails
    because of live text."""
    if not live_id or not isinstance(live_id, str) or not enabled():
        return False
    try:
        length_ms = int(length_ms)
    except (TypeError, ValueError, OverflowError):
        return False
    from src.services.live_text import MAX_START_MS
    if not 0 < length_ms <= MAX_START_MS:
        return False
    return bool(LiveText.query.filter(
        LiveText.id == live_id, LiveText.user_id == recording.user_id, LiveText.recording_id.is_(None)).update(
        {'recording_id': recording.id, 'length_ms': length_ms, 'ended_at': datetime.utcnow()},
        synchronize_session=False))


def forget(recording_id):
    """Remove the live text of a recording, after its transcript was stored."""
    for live in LiveText.query.filter_by(recording_id=recording_id).all():
        db.session.delete(live)
    db.session.commit()


def from_live_text(recording, path, connector, request, job, count_usage):
    """The transcript of the recording as a TranscriptionResponse, or None.

    request is the TranscriptionRequest of the full transcription without its
    audio, which is the file at path. count_usage(seconds) is called for the
    sound that is sent.
    """
    live = LiveText.query.filter_by(recording_id=recording.id).first() if enabled() else None
    if live is None:
        return None
    try:
        return _build(live, recording, path, connector, request, job, count_usage)
    except Exception as error:  # JobCanceled is a BaseException and passes
        db.session.rollback()
        logger.warning(f"Recording {recording.id}: the live text cannot be used ({describe_error(error)}); "
                       "the recording is transcribed in full")
        return None


def _build(live, recording, path, connector, request, job, count_usage):
    from src.services.transcription import TranscriptionResponse, TranscriptionSegment

    def full(reason):
        logger.info(f"Recording {recording.id}: transcribed in full, not from the live text ({reason})")

    recording_id, length_ms = recording.id, live.length_ms or 0
    if live.settings_key != settings_key(connector, request.model, request.language, request.hotwords, request.prompt):
        return full('other settings')
    if request.diarize and not connector.can_label_speakers():
        return full('the service cannot label speakers without transcribing')
    covered = json.loads(live.covered) if live.covered else []
    rows = [(row.start_ms, row.end_ms, row.text, json.loads(row.words) if row.words else None)
            for row in LiveTextSegment.query.filter_by(live_text_id=live.id).order_by(LiveTextSegment.id)]
    language = live.detected_language
    db.session.commit()     # no connection is held while the audio is read

    levels, audio_ms = _levels(path, job)
    if abs(audio_ms - length_ms) > MAX_DRIFT_MS:
        return full(f'the audio has {audio_ms} ms, the live text {length_ms} ms')
    gaps = missing(covered, _sound(levels), audio_ms)
    missing_ms = sum(end - start for start, end in gaps)
    if missing_ms > MAX_MISSING_SHARE * audio_ms:
        return full(f'{missing_ms} of {audio_ms} ms are missing')

    for start, end in gaps:
        for begin, stop in _parts(start, end, levels):
            job.check_cancel()
            answer = connector.transcribe(_gap_request(request, path, begin, stop))
            count_usage((stop - begin) / 1000)
            rows += _rows(answer, begin, stop)
    rows.sort(key=lambda row: row[0])
    if not rows:
        return full('no text')

    response = TranscriptionResponse(text=' '.join(row[2] for row in rows), language=request.language or language,
                                     provider=connector.PROVIDER_NAME, model=request.model or '')
    if request.diarize:
        job.check_cancel()
        with open(path, 'rb') as audio:
            turns = connector.label_speakers(dataclasses.replace(request, audio_file=audio))
        response.segments = with_speakers(rows, turns.segments or [])
        response.speakers = sorted({segment.speaker for segment in response.segments if segment.speaker})
        response.speaker_embeddings = {label: vector for label, vector in (turns.speaker_embeddings or {}).items()
                                       if label in response.speakers} or None
        if not response.speakers:
            return full('no speakers were found')
        response.normalize_speaker_labels()
    elif connector.UNLABELED_SPEAKER:
        # As this connector's own answer without speaker labels: with times.
        response.segments = [TranscriptionSegment(text=text, speaker=connector.UNLABELED_SPEAKER,
                                                  start_time=begin / 1000, end_time=end / 1000)
                             for begin, end, text, _ in rows]
    logger.info(f"Recording {recording_id}: transcript taken from the live text, {len(gaps)} missing parts "
                f"({missing_ms} of {audio_ms} ms) transcribed")
    return response


def _levels(path, job):
    """(level of each 20 ms block, length in ms) of the audio."""
    levels, samples, at = [], 0, 0
    while True:
        job.check_cancel()
        part = np.frombuffer(decode_span_to_pcm(path, at, DECODE_SECONDS, SAMPLE_RATE), dtype='<f4')
        samples += part.size
        part = part[:part.size // BLOCK * BLOCK].reshape(-1, BLOCK)
        levels.append(np.sqrt(np.mean(np.square(part, dtype=np.float64), axis=1)))
        if part.size < DECODE_SECONDS * SAMPLE_RATE:
            return np.concatenate(levels), round(samples / SAMPLE_RATE * 1000)
        at += DECODE_SECONDS


def _sound(levels):
    """Whether each block has sound: the rule of the browser, with the noise of the room followed."""
    out, noise = np.zeros(len(levels), dtype=bool), MAX_NOISE
    for i, level in enumerate(levels):
        noise = max(level, 1e-5) if level < noise else min(MAX_NOISE, noise * 1.001)
        out[i] = level > max(MIN_LEVEL, noise * 2.5)
    return out


def missing(covered, sound, length_ms):
    """[(start, end)] in ms of the parts with sound that no piece covers."""
    gaps, at = [], 0
    for start, end in sorted(map(tuple, covered)) + [(length_ms, length_ms)]:
        if start > at:
            first, last = at // 20, min(-(-start // 20), len(sound))
            heard = np.flatnonzero(sound[first:last])
            if len(heard) * 20 >= MIN_GAP_SOUND_MS:
                # A little silence is kept around the sound.
                gaps.append((max(at, (first + int(heard[0])) * 20 - 300),
                             min(start, (first + int(heard[-1]) + 1) * 20 + 300)))
        at = max(at, end)
    joined = []
    for start, end in gaps:
        # Only across silence: two gaps with a piece between them stay apart.
        if joined and start - joined[-1][1] < JOIN_GAPS_MS and not any(
                a < start and b > joined[-1][1] for a, b in covered):
            joined[-1] = (joined[-1][0], end)
        else:
            joined.append((start, end))
    return joined


def _parts(start, end, levels):
    """The gap in parts of at most MAX_GAP_SECONDS, each cut at the quietest place of its last seconds."""
    while end - start > MAX_GAP_SECONDS * 1000:
        stop = start + MAX_GAP_SECONDS * 1000
        first = (stop - LOOK_BACK_SECONDS * 1000) // 20
        cut = (first + int(np.argmin(levels[first:stop // 20]))) * 20
        yield start, cut
        start = cut
    yield start, end


def _gap_request(request, path, begin, stop):
    from src.services.transcription import TranscriptionRequest
    samples = np.frombuffer(decode_span_to_pcm(path, begin / 1000, (stop - begin) / 1000, SAMPLE_RATE), dtype='<f4')
    out = io.BytesIO()
    with wave.open(out, 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes((np.clip(samples, -1, 1) * 32767).astype('<i2').tobytes())
    out.seek(0)
    return TranscriptionRequest(audio_file=out, filename='part.wav', mime_type='audio/wav', language=request.language,
                                prompt=request.prompt, hotwords=request.hotwords, model=request.model,
                                diarize=False, word_times=request.diarize, should_cancel=request.should_cancel)


def _rows(response, begin, stop):
    from src.services.live_text import _texts, words_of
    words = words_of(response)
    return [(begin + start, begin + end, text,
             [[begin + a, begin + b, word] for a, b, word in words.get(index, ())] or None)
            for index, start, end, _, text in _texts(response, stop - begin)]


def with_speakers(rows, turns):
    """Segments with the speaker of the turn each word is in.

    A turn without a word next to it adds nothing, and a word outside of every
    turn gets the speaker of the nearest one. A segment is divided where the
    speaker changes."""
    from src.services.transcription import TranscriptionSegment
    turns = sorted((t.start_time * 1000, t.end_time * 1000, t.speaker) for t in turns
                   if t.speaker and t.start_time is not None and t.end_time is not None)
    starts = np.array([t[0] for t in turns])
    ends = np.array([t[1] for t in turns])

    def speaker_at(begin, end):
        if not turns:
            return None
        shared = np.minimum(ends, end) - np.maximum(starts, begin)
        best = float(shared.max())
        # Two people at once: the shorter turn is the one that interrupts.
        close = np.flatnonzero(shared >= best - 1)
        return turns[int(min(close, key=lambda i: ends[i] - starts[i]))][2]

    segments = []
    for begin, end, text, words in rows:
        if not words:
            pieces = text.split()
            step = (end - begin) / max(len(pieces), 1)
            words = [[begin + i * step, begin + (i + 1) * step, word] for i, word in enumerate(pieces)]
        run = []
        for a, b, word in words:
            speaker = speaker_at(a, max(b, a + 1))
            if run and run[-1][0] == speaker:
                run[-1][2] = b
                run[-1][3].append(word)
            else:
                run.append([speaker, a, b, [word]])
        for speaker, a, b, said in run:
            segments.append(TranscriptionSegment(text=' '.join(w.strip() for w in said), speaker=speaker,
                                                 start_time=a / 1000, end_time=b / 1000))
    return segments
