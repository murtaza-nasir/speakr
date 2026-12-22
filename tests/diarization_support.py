"""Fixtures and helpers for diarization-label tests.

Moved verbatim out of tests/test_diarization_label_normalization.py and
tests/test_chunk_voice_matching.py so importing tests no longer depend on
those test modules.
"""
import json
import os
import sys
import time
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import src.tasks.processing as proc
from src.app import app, db
from src.models import ProcessingJob, Recording, TranscriptionUsage, User
from src.services.transcription.base import ConnectorSpecifications
class _FakeConnector:
    """Returns a prepared response per call and records the requests."""
    PROVIDER_NAME = 'label-test'
    SUPPORTS_TASK_RESUME = False
    specifications = ConnectorSpecifications()
    supports_diarization = True
    default_diarize = True
    model = 'label-test-model'

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def supports(self, capability):
        return False

    def transcribe(self, request):
        self.requests.append(SimpleNamespace(known_speaker_names=request.known_speaker_names,
                                             known_speaker_references=request.known_speaker_references))
        return self.responses.pop(0)


@pytest.fixture
def recording():
    with app.app_context():
        suffix = uuid.uuid4().hex[:8]
        user = User(username=f'dln_{suffix}', email=f'dln_{suffix}@local.test', password='x')
        db.session.add(user)
        db.session.commit()
        rec = Recording(user_id=user.id, title='labels', original_filename='labels.mp3',
                        audio_path='local://labels.mp3', status='PENDING')
        db.session.add(rec)
        db.session.commit()
        path = os.path.join(app.config['UPLOAD_FOLDER'], f'dln_{rec.id}.mp3')
        with open(path, 'wb') as handle:
            handle.write(b'\x00' * 1024)
        recording_id, user_id = rec.id, user.id
        try:
            yield SimpleNamespace(id=recording_id, path=path)
        finally:
            if os.path.exists(path):
                os.remove(path)
            # Each call to the real worker records two minutes for the fake
            # file. Do not change the baseline of later usage/overview tests.
            db.session.rollback()
            ProcessingJob.query.filter_by(recording_id=recording_id).delete()
            TranscriptionUsage.query.filter_by(user_id=user_id).delete()
            Recording.query.filter_by(id=recording_id).delete()
            User.query.filter_by(id=user_id).delete()
            db.session.commit()


def _ingest(recording, connector, needs_chunking=False, task=None):
    converted = MagicMock()
    converted.was_converted = False
    with patch('src.services.transcription.get_connector', return_value=connector), \
         patch.object(proc, 'is_video_file', return_value=False), \
         patch.object(proc, 'convert_if_needed', return_value=converted), \
         patch.object(proc.llm_config, 'is_configured', return_value=True), \
         patch.object(proc, 'ENABLE_INQUIRE_MODE', False), \
         patch.object(proc, 'generate_title_task'), \
         patch.object(proc, 'generate_summary_only_task'), \
         patch.object(proc, 'chunking_service') as chunker:
        chunker.needs_chunking.return_value = needs_chunking
        chunker.get_audio_duration.return_value = 120.0
        if task is not None:
            return task(chunker)
        return proc.transcribe_with_connector(
            app.app_context(), recording.id, recording.path, 'labels.mp3', time.time(), mime_type='audio/mpeg')


def _stored(recording_id):
    db.session.expire_all()
    rec = db.session.get(Recording, recording_id)
    embeddings = rec.speaker_embeddings
    if isinstance(embeddings, str):
        embeddings = json.loads(embeddings)
    return [s['speaker'] for s in json.loads(rec.transcription)], embeddings


def _chunks(tmp_path, count):
    chunks = []
    for index in range(count):
        path = tmp_path / f'chunk{index}.mp3'
        path.write_bytes(b'chunk audio %d' % index)
        chunks.append({'index': index, 'path': str(path), 'filename': path.name, 'size_mb': 0.1,
                       'start_time': index * 10.0, 'end_time': (index + 1) * 10.0, 'duration': 10.0})
    return chunks


def _stored_speakers(response):
    return [segment['speaker'] for segment in json.loads(response.to_storage_format())]


def _incognito(tmp_path, connector, needs_chunking=False, chunker=None):
    upload = tmp_path / 'visit.mp3'
    upload.write_bytes(b'\x00' * 2048)
    registry = SimpleNamespace(get_active_connector=lambda: connector)
    from src.utils.audio_conversion import ConversionResult
    same = ConversionResult(output_path=str(upload), mime_type='audio/mpeg', was_converted=False,
                            was_compressed=False, original_size=1, final_size=1,
                            original_codec='mp3', final_codec='mp3')
    with app.app_context(), \
         patch('src.services.transcription.registry.get_registry', return_value=registry), \
         patch.object(proc, 'convert_if_needed', return_value=same), \
         patch.object(proc.llm_config, 'is_configured', return_value=False), \
         patch.object(proc, 'chunking_service', chunker or MagicMock()) as service:
        service.needs_chunking.return_value = needs_chunking
        return proc.transcribe_incognito(str(upload), 'visit.mp3', language='en')
def _run_chunked(recording, tmp_path, *responses):
    connector = _FakeConnector(*responses)

    def run(chunker):
        chunker.create_chunks.return_value = _chunks(tmp_path, len(responses))
        with patch('src.audio_chunking.extract_speaker_samples', return_value={}):
            return proc.transcribe_with_connector(
                app.app_context(), recording.id, recording.path, 'labels.mp3', time.time(),
                mime_type='audio/mpeg')

    _ingest(recording, connector, needs_chunking=True, task=run)
    return _stored(recording.id)
