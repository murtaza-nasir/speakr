"""Opt-in CPU voice embeddings for saved, diarized recordings without vectors.

The worker has already normalized the labels. Only the worker's own audio
paths reach FFmpeg. No audio clips are written or sent to another service.
"""

import hashlib
import logging
import math
import os
import subprocess
import threading
from collections import defaultdict
from functools import lru_cache
from importlib.util import find_spec

import numpy as np

from src.services import voice_profiles
from src.utils.speaker_labels import raw_label_scheme

logger = logging.getLogger(__name__)

# One known model and preprocessing recipe per space. Never infer compatibility
# with a backend from its output dimension, even if both return 192 floats.
MODEL_SHA256 = '53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b'
FINGERPRINT = 'local:' + MODEL_SHA256[:58]
DIMENSION = 192
SAMPLE_RATE = 16000
MAX_SECONDS = 24
MAX_TURNS = 8
MAX_SPEAKERS = 12
_inference_lock = threading.Lock()


def configured():
    """The account page can offer the voice threshold without loading a model."""
    path = os.environ.get('LOCAL_SPEAKER_EMBEDDING_MODEL')
    return bool(path and os.path.isfile(path) and find_spec('sherpa_onnx'))


@lru_cache(maxsize=1)
def _extractor(path, mtime_ns):
    with open(path, 'rb') as model:
        if hashlib.file_digest(model, 'sha256').hexdigest() != MODEL_SHA256:
            raise ValueError('Unexpected speaker model checksum')
    import sherpa_onnx

    config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=path, num_threads=2, provider='cpu')
    return sherpa_onnx.SpeakerEmbeddingExtractor(config)


def _windows(segments):
    """Use whole turns with no overlap. Even unnamed turns block a sample."""
    turns = []
    for segment in segments or ():
        start, end = segment.start_time, segment.end_time
        if (start is None or end is None or not math.isfinite(start) or not math.isfinite(end)
                or not 0 <= start < end):
            # Cannot tell which other turns an untimed voice might overlap.
            return
        turns.append((start, end, segment.speaker))
    turns.sort(key=lambda turn: turn[0])
    by_speaker = defaultdict(list)
    latest_end = 0
    for i, (start, end, label) in enumerate(turns):
        next_start = turns[i + 1][0] if i + 1 < len(turns) else math.inf
        if (latest_end <= start and end <= next_start and end - start >= 0.6
                and raw_label_scheme(label)[0] == 'canonical'):
            by_speaker[label].append((start, end - start))
        latest_end = max(latest_end, end)

    # Prefer speakers with the most usable speech. Bound work on files where
    # a service gives every utterance a new speaker number.
    candidates = []
    for label, spans in by_speaker.items():
        longest = sorted(spans, key=lambda span: -span[1])[:MAX_TURNS]
        seconds = sum(duration for _, duration in longest)
        if min(seconds, MAX_SECONDS) >= max(2, voice_profiles.MIN_SPEECH_SECONDS):
            candidates.append((seconds, label, longest))
    for _, label, longest in sorted(candidates, reverse=True)[:MAX_SPEAKERS]:
        yield label, longest


def _decode(path, start, duration):
    pcm = subprocess.run([
        'ffmpeg', '-nostdin', '-v', 'error', '-ss', str(start),
        '-protocol_whitelist', 'file,pipe', '-i', os.path.abspath(path),
        '-t', str(duration), '-vn', '-ac', '1', '-ar', str(SAMPLE_RATE), '-f', 'f32le', '-',
    ], check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15).stdout
    return np.frombuffer(pcm, dtype='<f4')


def _extract(model_path, path, segments, job):
    vectors = {}
    for label, spans in _windows(segments):
        clips = []
        remaining = MAX_SECONDS * SAMPLE_RATE
        for start, duration in spans:
            job.check_cancel()
            samples = _decode(path, start, min(duration, remaining / SAMPLE_RATE))[:remaining]
            if samples.size and np.isfinite(samples).all() and np.max(np.abs(samples)) > 0.001:
                clips.append(samples)
                remaining -= samples.size
            if not remaining:
                break
        if sum(clip.size for clip in clips) < max(2, voice_profiles.MIN_SPEECH_SECONDS) * SAMPLE_RATE:
            continue
        job.check_cancel()
        with _inference_lock:
            model = _extractor(model_path, os.stat(model_path).st_mtime_ns)
            stream = model.create_stream()
            stream.accept_waveform(SAMPLE_RATE, np.concatenate(clips))
            stream.input_finished()
            if model.is_ready(stream):
                vector = voice_profiles.normalize(model.compute(stream))
                if vector is not None and vector.size == DIMENSION:
                    vectors[label] = vector.tolist()
    return vectors


def _space_id():
    """Register a local-only space without changing the backend or legacy space.

    Serialize first use across workers. Use a short, separate transaction so
    failure cannot roll back the transcript or commit any of the job's writes.
    """
    from sqlalchemy import select

    from src.database import db
    from src.models import VoiceEmbeddingSpace

    table = VoiceEmbeddingSpace.__table__
    lookup = select(table.c.id).where(table.c.backend_fingerprint == FINGERPRINT,
                                      table.c.dimension == DIMENSION)
    with db.engine.connect() as conn:
        existing = conn.scalar(lookup)
        if existing is not None:
            return existing
    with db.engine.begin() as conn:
        if conn.dialect.name == 'sqlite':
            conn.exec_driver_sql('BEGIN IMMEDIATE')
        elif conn.dialect.name == 'postgresql':
            conn.exec_driver_sql('LOCK TABLE voice_embedding_space IN SHARE ROW EXCLUSIVE MODE')
        existing = conn.scalar(lookup)
        if existing is not None:
            return existing
        return conn.execute(table.insert().values(
            dimension=DIMENSION, backend_fingerprint=FINGERPRINT)).inserted_primary_key[0]


def extract(parts, job):
    """Return (space id, vectors per part) or None. Never retry a successful ASR call."""
    model_path = os.environ.get('LOCAL_SPEAKER_EMBEDDING_MODEL')
    if not model_path:
        return None
    try:
        if not os.path.isfile(model_path):
            logger.warning('Local speaker model file is unavailable, keeping the transcript without vectors')
            return None
        vectors = [_extract(model_path, path, segments, job) for path, segments in parts]
        job.check_cancel()
        if any(vectors):
            return _space_id(), vectors
    except Exception as exc:
        # JobCanceled derives from BaseException and must still stop this job.
        # Native errors can include paths or audio details. Keep them out of logs.
        logger.warning('Skipping local speaker embeddings (%s)', type(exc).__name__)
    return None
