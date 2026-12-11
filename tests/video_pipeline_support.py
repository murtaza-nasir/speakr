"""Runs the transcription task, or an incognito transcription, on a real
video file for the video tests.

The video is made with the image's ffmpeg, and the audio is extracted with
it. The ASR connector, the conversion step, the duration probe, storage and
the follow-up jobs are replaced, so a run is fast and offline. The returned
``VideoRun`` holds what the task did: the stored row, what the connector
received, and which files were left behind.
"""

import os
import shutil
import subprocess
import time
from contextlib import ExitStack
from dataclasses import dataclass, field
from unittest.mock import MagicMock, patch

import pytest

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def make_video(path, seconds=2):
    """Write a small WebM with a picture and a sine tone."""
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error",
         "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=64x48:rate=5",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-c:v", "libvpx", "-c:a", "libopus", "-shortest", str(path)],
        check=True, capture_output=True,
    )
    return str(path)


@dataclass
class VideoRun:
    audio_path: str = None
    mime_type: str = None
    duration: float = None
    status: str = None
    sent_filename: str = None
    sent_mime: str = None
    sent_path: str = None
    at_send: object = None
    extract_kwargs: list = field(default_factory=list)
    extracted: list = field(default_factory=list)
    converted: list = field(default_factory=list)
    probed: list = field(default_factory=list)
    stored: list = field(default_factory=list)
    deleted: list = field(default_factory=list)


def run_video_transcription(video_path, *, retention=False, passthrough=False,
                            keep_audio_only=False, durations=None, at_send=None):
    """Transcribe ``video_path`` as a new recording and report what happened.

    ``retention`` and ``passthrough`` pin VIDEO_RETENTION and
    VIDEO_PASSTHROUGH_ASR; None leaves the saved setting in effect.

    ``durations`` maps a file path to the length the duration probe reports
    for it; other files report 2.0 seconds. ``at_send`` is called with the
    path of the file the connector receives, and its result is kept in
    ``VideoRun.at_send``. The stored locator resolves to ``video_path``.
    """
    import src.tasks.processing as proc
    from src.app import app, db
    from src.models import ProcessingJob, Recording
    from src.services.transcription.base import TranscriptionResponse
    from tests.support import make_user

    run = VideoRun()
    durations = durations or {}
    real_extract = proc.extract_audio_from_video

    def extract(path, *args, **kwargs):
        run.extract_kwargs.append(kwargs)
        result = real_extract(path, *args, **kwargs)
        run.extracted.append(result[0])
        return result

    def convert(**kwargs):
        run.converted.append(kwargs["filepath"])
        return MagicMock(was_converted=False)

    def duration(path):
        run.probed.append(path)
        return durations.get(path, 2.0)

    def transcribe(request):
        run.sent_filename = request.filename
        run.sent_mime = request.mime_type
        if at_send is not None:
            run.at_send = at_send(request.audio_file.name)
        return TranscriptionResponse(text="A transcript of the video.",
                                     provider="test-connector", model="test-model")

    connector = MagicMock(PROVIDER_NAME="test-connector", model="test-model",
                          supports_diarization=False, default_diarize=False)
    connector.specifications = MagicMock(max_duration_seconds=1800,
                                         handles_chunking_internally=False,
                                         recommended_chunk_seconds=600,
                                         unsupported_codecs=[])
    connector.transcribe.side_effect = transcribe

    storage = MagicMock()
    storage.resolve_local_filesystem_path.side_effect = lambda locator: str(video_path)
    storage.build_recording_key.side_effect = lambda name, rid: f"recordings/{rid}/{name}"

    def upload(local_path, key, **kwargs):
        run.stored.append(key)
        return MagicMock(locator=f"local://{key}")

    storage.upload_local_file.side_effect = upload
    storage.delete.side_effect = lambda locator, **kwargs: run.deleted.append(locator)

    chunking = MagicMock()
    chunking.needs_chunking.return_value = False
    chunking.get_audio_duration.side_effect = duration

    with app.app_context():
        user = make_user("video_run")
        recording = Recording(user_id=user.id, original_filename=os.path.basename(video_path),
                              audio_path="local://recordings/original-video",
                              status="PENDING", keep_audio_only=keep_audio_only)
        db.session.add(recording)
        db.session.commit()
        recording_id = recording.id
        with ExitStack() as patches:
            for name, value in (("VIDEO_RETENTION", retention), ("VIDEO_PASSTHROUGH_ASR", passthrough)):
                if value is not None:
                    patches.enter_context(patch.object(proc, name, value))
            for target, kwargs in (
                ("src.services.transcription.get_connector", dict(return_value=connector)),
                ("src.services.storage.get_storage_service", dict(return_value=storage)),
                ("src.tasks.processing.extract_audio_from_video", dict(side_effect=extract)),
                ("src.tasks.processing.convert_if_needed", dict(side_effect=convert)),
                ("src.tasks.processing.chunking_service", dict(new=chunking)),
                ("src.tasks.processing.llm_config.is_configured", dict(return_value=False)),
                ("src.tasks.processing.ENABLE_INQUIRE_MODE", dict(new=False)),
                ("src.tasks.processing.generate_title_task", {}),
                ("src.tasks.processing.generate_summary_only_task", {}),
            ):
                patches.enter_context(patch(target, **kwargs))
            proc.transcribe_with_connector(app.app_context(), recording_id, video_path,
                                           os.path.basename(video_path), time.time())
        db.session.expire_all()
        row = db.session.get(Recording, recording_id)
        run.audio_path, run.mime_type = row.audio_path, row.mime_type
        run.duration, run.status = row.audio_duration_seconds, row.status
        ProcessingJob.query.filter_by(recording_id=recording_id).delete()
        db.session.delete(row)
        db.session.commit()
    return run


def run_incognito_video(video_path, *, passthrough):
    """Transcribe ``video_path`` in incognito mode and report what happened.

    ``passthrough`` pins VIDEO_PASSTHROUGH_ASR. The audio is extracted with the
    image's ffmpeg; the connector, the conversion step and the chunking
    service are replaced. ``VideoRun.sent_path`` is the file the connector
    received.
    """
    import src.tasks.processing as proc
    from src.app import app
    from src.services.transcription.base import TranscriptionResponse
    from src.utils.audio_conversion import ConversionResult

    run = VideoRun()
    real_extract = proc.extract_audio_from_video

    def extract(path, *args, **kwargs):
        run.extract_kwargs.append(kwargs)
        result = real_extract(path, *args, **kwargs)
        run.extracted.append(result[0])
        return result

    def convert(**kwargs):
        run.converted.append(kwargs["filepath"])
        return ConversionResult(output_path=kwargs["filepath"], mime_type="audio/mpeg", was_converted=False,
                                was_compressed=False, original_size=1, final_size=1,
                                original_codec="mp3", final_codec="mp3")

    def transcribe(request):
        run.sent_filename, run.sent_mime = request.filename, request.mime_type
        run.sent_path = request.audio_file.name
        return TranscriptionResponse(text="A transcript of the video.",
                                     provider="test-connector", model="test-model")

    connector = MagicMock(PROVIDER_NAME="test-connector", model="test-model",
                          supports_diarization=False, default_diarize=False)
    connector.specifications = MagicMock(max_duration_seconds=1800,
                                         handles_chunking_internally=False,
                                         recommended_chunk_seconds=600,
                                         unsupported_codecs=[])
    connector.transcribe.side_effect = transcribe
    registry = MagicMock()
    registry.get_active_connector.return_value = connector

    chunking = MagicMock()
    chunking.needs_chunking.return_value = False
    chunking.get_audio_duration.return_value = 2.0

    with app.app_context(), \
            patch.object(proc, "VIDEO_PASSTHROUGH_ASR", passthrough), \
            patch("src.services.transcription.get_registry", return_value=registry), \
            patch("src.tasks.processing.extract_audio_from_video", side_effect=extract), \
            patch("src.tasks.processing.convert_if_needed", side_effect=convert), \
            patch("src.tasks.processing.chunking_service", new=chunking), \
            patch("src.tasks.processing.llm_config.is_configured", return_value=False):
        result = proc.transcribe_incognito(str(video_path), os.path.basename(video_path))
    assert result["error"] is None, result
    return run
