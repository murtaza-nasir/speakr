"""Opt-in CPU voice embeddings for saved, diarized recordings without vectors.

The worker has already normalized the labels. Only the worker's own audio
paths reach FFmpeg. No audio clips are written or sent to another service.

The published images hold the package and the model file, so the feature is
turned on with one switch and is off until an administrator does so: a voice
embedding is biometric data, and an update changes nothing by itself.

Configuration is read here and nowhere else: the local_speaker_embeddings
System Setting (the switch, off by default) and the path of the model file,
which is the file of the image unless LOCAL_SPEAKER_EMBEDDING_MODEL names
another copy of the same model. state() says in one word whether vectors are
computed and, if not, why; active() is the yes or no of it.
"""

import hashlib
import logging
import os
import threading
from importlib.util import find_spec

import numpy as np

from src.services import voice_profiles
from src.utils.ffmpeg_utils import FFmpegError, decode_span_to_pcm
from src.utils.speaker_labels import raw_label_scheme

logger = logging.getLogger(__name__)

# One known model and preprocessing recipe per space. Never infer compatibility
# with a backend from its output dimension, even if both return 192 floats.
MODEL_SHA256 = '53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b'
# Where the Dockerfile puts the model (its speaker-model stage has the same
# path and the same SHA-256; a change is made in both places).
BUNDLED_MODEL_PATH = '/opt/speakr/models/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx'
FINGERPRINT = 'local:' + MODEL_SHA256[:58]
DIMENSION = 192
SAMPLE_RATE = 16000
# Audio per label that reaches the model, the longest clean stretches first.
MAX_SECONDS = 24
# A shorter stretch is not decoded: a start of FFmpeg for a syllable.
MIN_CLIP_SECONDS = 0.6
# Labels per file or chunk, those with the most usable speech first. A label
# needs the speech minimum alone, so the count is small for any real meeting;
# the limit bounds the work for a result with a new number on every utterance.
MAX_SPEAKERS = 32
# Shown by a job while the vectors are computed (ProcessingJob.stage_detail).
STAGE_DETAIL = 'voices'

STATE_ACTIVE = 'active'
STATE_OFF = 'off'                       # the switch is off (the default)
STATE_NO_PACKAGE = 'package_missing'    # an installation without the extractor package
STATE_NO_MODEL_FILE = 'model_missing'   # no file at the path
STATE_WRONG_MODEL = 'model_invalid'     # a file, but not the expected model
STATE_LOAD_FAILED = 'model_load_failed'  # the expected file, and the library refused it

_inference_lock = threading.Lock()
_check_lock = threading.Lock()
# What the last check of the package and the model file found, for the file
# as it was then: (path, size, mtime) -> state. The digest of the file is
# computed once per process, and a cause is logged once.
_checked = {}
_models = {}


def model_path():
    """The path of the model file: LOCAL_SPEAKER_EMBEDDING_MODEL when it is
    set, otherwise the file of the image."""
    return (os.environ.get('LOCAL_SPEAKER_EMBEDDING_MODEL') or '').strip() or BUNDLED_MODEL_PATH


def enabled():
    """The switch: the local_speaker_embeddings System Setting, else .env."""
    from src.database import db
    from src.utils import system_settings
    # Read without a flush: the worker holds the unsaved transcript, and the
    # space is registered through another connection.
    with db.session.no_autoflush:
        return bool(system_settings.get('local_speaker_embeddings'))


def _signature(path):
    try:
        stat = os.stat(path)
    except OSError:
        return path, None, None
    return (path, stat.st_size, stat.st_mtime_ns) if os.path.isfile(path) else (path, None, None)


def _installation_state(path):
    """Check the package and the model file. No audio is read for this."""
    if not find_spec('sherpa_onnx'):
        return STATE_NO_PACKAGE, ('the sherpa-onnx package is not installed '
                                  '(the published images include it; elsewhere install requirements-voice.lock)')
    if not os.path.isfile(path):
        return STATE_NO_MODEL_FILE, f'model file not found at {path}'
    with open(path, 'rb') as model:
        digest = hashlib.file_digest(model, 'sha256').hexdigest()
    if digest != MODEL_SHA256:
        return STATE_WRONG_MODEL, f'the file at {path} is not the expected model (SHA-256 {digest[:12]}…)'
    return STATE_ACTIVE, None


def state():
    """One of the STATE_ values: whether vectors are computed, or the cause."""
    if not enabled():
        return STATE_OFF
    path = model_path()
    signature = _signature(path)
    with _check_lock:
        found = _checked.get(signature)
        if found is None:
            try:
                found, cause = _installation_state(path)
            except OSError as error:
                found, cause = STATE_NO_MODEL_FILE, f'model file at {path} cannot be read ({type(error).__name__})'
            _checked.clear()
            _checked[signature] = found
            if cause:
                logger.warning('Local speaker embeddings are not active: %s. '
                               'Transcripts are stored without voice vectors.', cause)
            else:
                logger.info('Local speaker embeddings are active (CAM++, %d dimensions)', DIMENSION)
    return found


def active():
    """True when vectors are computed for recordings without native ones."""
    return state() == STATE_ACTIVE


def status():
    """What the admin page shows: the state, the switch and the path."""
    return {'state': state(), 'enabled': enabled(), 'model_path': model_path(),
            'space_id': space_id()}


def _extractor(path):
    """The loaded model. Called only after state() found the expected file."""
    signature = _signature(path)
    with _inference_lock:       # one load, also when two workers start together
        model = _models.get(signature)
        if model is None:
            try:
                import sherpa_onnx

                config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=path, num_threads=2, provider='cpu')
                model = sherpa_onnx.SpeakerEmbeddingExtractor(config)
            except Exception as error:
                # The same file fails the same way for the next recording.
                with _check_lock:
                    _checked.clear()
                    _checked[signature] = STATE_LOAD_FAILED
                logger.warning('Local speaker embeddings are not active: the model at %s could not be loaded (%s). '
                               'Transcripts are stored without voice vectors.', path, type(error).__name__)
                return None
            _models.clear()
            _models[signature] = model
    return model


def _windows(segments):
    """Per label, the clips to decode: [(start, seconds)], the longest first.

    "Alone" is the rule of the reference clips (audio_chunking): overlapping
    speech is cut off a turn, an unidentified voice blocks, a segment without
    usable times is skipped. Only the labels of a diarizer take part, so a
    voice the service named gets no vector under that name.
    """
    from src.audio_chunking import solo_speech_runs

    minimum = max(2, voice_profiles.MIN_SPEECH_SECONDS)
    candidates = []
    for label, runs in solo_speech_runs(segments or ()).items():
        if raw_label_scheme(label)[0] != 'canonical':
            continue
        clips, audio, speech = [], 0.0, 0.0
        for start, end, spoken in sorted(runs, key=lambda run: (-run[2], run[0])):
            if spoken < MIN_CLIP_SECONDS or audio >= MAX_SECONDS:
                break
            seconds = min(end - start, MAX_SECONDS - audio)
            clips.append((start, seconds))
            audio += seconds
            speech += spoken * seconds / (end - start)
        if speech >= minimum:
            candidates.append((speech, label, clips))
    # Prefer speakers with the most usable speech.
    candidates.sort(key=lambda candidate: (-candidate[0], candidate[1]))
    if len(candidates) > MAX_SPEAKERS:
        logger.info('Local speaker embeddings: %d of %d labels with enough speech get a vector',
                    MAX_SPEAKERS, len(candidates))
    for _, label, clips in candidates[:MAX_SPEAKERS]:
        yield label, clips


def _decode(path, start, duration):
    return np.frombuffer(decode_span_to_pcm(path, start, duration, SAMPLE_RATE), dtype='<f4')


def _extract(model, path, segments, job):
    vectors = {}
    for label, clips in _windows(segments):
        samples = []
        remaining = MAX_SECONDS * SAMPLE_RATE
        for start, duration in clips:
            job.check_cancel()
            # A report held back by the write interval is stored here.
            job.detail(STAGE_DETAIL)
            try:
                clip = _decode(path, start, min(duration, remaining / SAMPLE_RATE))[:remaining]
            except (FFmpegError, OSError, ValueError):
                # One clip that cannot be decoded is left out; the others count.
                continue
            if clip.size and np.isfinite(clip).all() and np.max(np.abs(clip)) > 0.001:
                samples.append(clip)
                remaining -= clip.size
            if not remaining:
                break
        if sum(clip.size for clip in samples) < max(2, voice_profiles.MIN_SPEECH_SECONDS) * SAMPLE_RATE:
            continue
        job.check_cancel()
        with _inference_lock:
            stream = model.create_stream()
            stream.accept_waveform(SAMPLE_RATE, np.concatenate(samples))
            stream.input_finished()
            if model.is_ready(stream):
                vector = voice_profiles.normalize(model.compute(stream))
                if vector is not None and vector.size == DIMENSION:
                    vectors[label] = vector.tolist()
    return vectors


def space_id(create=False):
    """The embedding space of the local model, or None while none exists."""
    return voice_profiles.local_space(FINGERPRINT, DIMENSION, create=create)


def extract(parts, job):
    """Return (space id, vectors per part) or None. Never retry a successful ASR call.

    parts is a sequence of (audio path, segments). The package and the model
    file are checked before any audio is read, once per process, and a cause
    that will not go away is not tried again for the next recording.
    """
    try:
        if not active():
            return None
        model = _extractor(model_path())
        if model is None:
            return None
        job.detail(STAGE_DETAIL)
        vectors = [_extract(model, path, segments, job) for path, segments in parts]
        job.check_cancel()
        if any(vectors):
            return space_id(create=True), vectors
    except Exception as exc:
        # JobCanceled derives from BaseException and must still stop this job.
        # Native errors can include paths or audio details. Keep them out of logs.
        logger.warning('Skipping local speaker embeddings (%s)', type(exc).__name__)
    return None
