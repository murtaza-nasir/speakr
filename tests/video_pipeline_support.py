"""Runs the transcription task, or an incognito transcription, on a real
video file for the video tests.

The video is made with the image's ffmpeg, and the audio is extracted with
it. The ASR connector, the conversion step, the duration probe, storage and
the follow-up jobs are replaced, so a run is fast and offline. With
``max_chunk_seconds`` the connector has a duration limit and the real chunking
service decides and cuts the chunks. The returned ``VideoRun`` holds what the
task did: the stored row, what the connector received, and which files were
left behind.
"""

import os
import subprocess
import time

import pytest
from contextlib import ExitStack
from dataclasses import dataclass, field
from unittest.mock import MagicMock, patch

import src.tasks.processing as proc
from src.app import app, db
from src.models import ProcessingJob, Recording, User
from src.models.transcription_usage import TranscriptionUsage
from src.services.transcription.base import ConnectorSpecifications, TranscriptionResponse

from tests.support import make_user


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


def make_audio(path, seconds=2):
    """Write a small MP3 with a sine tone."""
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         str(path)],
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
    sent_paths: list = field(default_factory=list)
    extract_kwargs: list = field(default_factory=list)
    extracted: list = field(default_factory=list)
    converted: list = field(default_factory=list)
    probed: list = field(default_factory=list)
    stored: list = field(default_factory=list)
    deleted: list = field(default_factory=list)


def _connector(transcribe, max_chunk_seconds=None):
    """A connector that answers with ``transcribe``. ``max_chunk_seconds`` is
    its duration limit: a longer file has to reach it in chunks."""
    connector = MagicMock(PROVIDER_NAME="test-connector", model="test-model",
                          supports_diarization=False, default_diarize=False)
    connector.specifications = MagicMock(max_duration_seconds=max_chunk_seconds or 1800,
                                         max_file_size_bytes=None,
                                         handles_chunking_internally=False,
                                         recommended_chunk_seconds=max_chunk_seconds or 600,
                                         unsupported_codecs=[])
    connector.transcribe.side_effect = transcribe
    return connector


def _chunking(max_chunk_seconds, duration):
    """The chunking service of a run: the real one when the connector has a
    chunk limit, else one that never chunks and reports ``duration(path)``."""
    if max_chunk_seconds:
        from src.audio_chunking import AudioChunkingService
        return AudioChunkingService()
    chunking = MagicMock()
    chunking.needs_chunking.return_value = False
    chunking.get_audio_duration.side_effect = duration
    return chunking


def run_video_transcription(video_path, *, retention=False, passthrough=False,
                            keep_audio_only=False, durations=None, at_send=None,
                            max_chunk_seconds=None):
    """Transcribe ``video_path`` as a new recording and report what happened.

    ``retention`` and ``passthrough`` pin VIDEO_RETENTION and
    VIDEO_PASSTHROUGH_ASR; None leaves the saved setting in effect.

    ``durations`` maps a file path to the length the duration probe reports
    for it; other files report 2.0 seconds. A list holds the answers of
    successive probes of that file, the last one repeated. ``at_send`` is
    called with the path of the file the connector receives, and its result is
    kept in ``VideoRun.at_send``. The stored locator resolves to
    ``video_path``. ``VideoRun.sent_paths`` holds every file the connector
    received, in order.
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
        value = durations.get(path, 2.0)
        if isinstance(value, list):
            value = value.pop(0) if len(value) > 1 else value[0]
        return value

    def transcribe(request):
        run.sent_filename = request.filename
        run.sent_mime = request.mime_type
        run.sent_paths.append(request.audio_file.name)
        if at_send is not None:
            run.at_send = at_send(request.audio_file.name)
        return TranscriptionResponse(text="A transcript of the video.",
                                     provider="test-connector", model="test-model")

    connector = _connector(transcribe, max_chunk_seconds)

    storage = MagicMock()
    storage.resolve_local_filesystem_path.side_effect = lambda locator: str(video_path)
    storage.build_recording_key.side_effect = lambda name, rid: f"recordings/{rid}/{name}"

    def upload(local_path, key, **kwargs):
        run.stored.append(key)
        return MagicMock(locator=f"local://{key}")

    storage.upload_local_file.side_effect = upload
    storage.delete.side_effect = lambda locator, **kwargs: run.deleted.append(locator)

    chunking = _chunking(max_chunk_seconds, duration)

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
                ("src.tasks.processing.time.sleep", {}),  # the pause between two chunks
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


def run_incognito_video(video_path, *, passthrough, max_chunk_seconds=None):
    """Transcribe ``video_path`` in incognito mode and report what happened.

    ``passthrough`` pins VIDEO_PASSTHROUGH_ASR. The audio is extracted with the
    image's ffmpeg; the connector, the conversion step and the chunking
    service are replaced. ``VideoRun.sent_path`` is the file the connector
    received last, ``VideoRun.sent_paths`` every file it received.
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
        run.sent_paths.append(run.sent_path)
        return TranscriptionResponse(text="A transcript of the video.",
                                     provider="test-connector", model="test-model")

    connector = _connector(transcribe, max_chunk_seconds)
    registry = MagicMock()
    registry.get_active_connector.return_value = connector

    chunking = _chunking(max_chunk_seconds, lambda path: 2.0)

    with app.app_context(), \
            patch.object(proc, "VIDEO_PASSTHROUGH_ASR", passthrough), \
            patch("src.services.transcription.registry.get_registry", return_value=registry), \
            patch("src.tasks.processing.extract_audio_from_video", side_effect=extract), \
            patch("src.tasks.processing.convert_if_needed", side_effect=convert), \
            patch("src.tasks.processing.chunking_service", new=chunking), \
            patch("src.tasks.processing.time.sleep"), \
            patch("src.tasks.processing.llm_config.is_configured", return_value=False):
        result = proc.transcribe_incognito(str(video_path), os.path.basename(video_path))
    assert result["error"] is None, result
    return run
ORIGINAL = "local://recordings/original-video"


@dataclass
class Run:
    row: object = None
    raised: object = None
    source: str = None
    audio: str = None
    extracted: list = field(default_factory=list)
    sent: list = field(default_factory=list)
    stored: list = field(default_factory=list)
    deleted: list = field(default_factory=list)


@pytest.fixture
def task(tmp_path):
    """run(...): transcribe a stored file as a new recording.

    ``probe`` is what the video probe answers (an exception is raised),
    ``extract_error`` what the extraction raises, ``upload_error`` what
    storage raises for the extracted audio. With ``ffmpeg_error`` the
    extraction itself runs and FFmpeg raises that error. ``duration`` is
    called with a path in place of the duration probe, which else answers
    2.0 seconds. Returns a Run.
    """
    made = []
    with app.app_context():
        def run(filename="talk.mp4", mime_type=None, probe=True, retention=False, extract_error=None,
                upload_error=None, ffmpeg_error=None, duration=None):
            user = make_user("vtp")
            recording = Recording(user_id=user.id, original_filename=filename, audio_path=ORIGINAL, status="PENDING")
            db.session.add(recording)
            db.session.commit()
            made.append((user.id, recording.id))

            result = Run(source=str(tmp_path / filename), audio=str(tmp_path / "talk_audio.mp3"))
            with open(result.source, "wb") as out:
                out.write(b"\x00" * 2048)

            def extract(path, **kwargs):
                result.extracted.append((path, kwargs))
                if extract_error is not None:
                    raise extract_error
                with open(result.audio, "wb") as out:
                    out.write(b"\xff\xfb" * 512)
                return result.audio, "audio/mpeg"

            def transcribe(request):
                result.sent.append((request.audio_file.name, request.filename, request.mime_type))
                return TranscriptionResponse(text="A transcript of the video.",
                                             provider="test-connector", model="test-model")

            connector = MagicMock(PROVIDER_NAME="test-connector", model="test-model",
                                  supports_diarization=False, default_diarize=False, SUPPORTS_TASK_RESUME=False)
            connector.specifications = ConnectorSpecifications()
            connector.transcribe.side_effect = transcribe

            def upload(local_path, key, **kwargs):
                if upload_error is not None:
                    raise upload_error
                result.stored.append(key)
                return MagicMock(locator=f"local://{key}")

            storage = MagicMock()
            storage.resolve_local_filesystem_path.side_effect = lambda locator: result.source
            storage.build_recording_key.side_effect = lambda name, rid: f"recordings/{rid}/{name}"
            storage.upload_local_file.side_effect = upload
            storage.delete.side_effect = lambda locator, **kwargs: result.deleted.append(locator)

            chunking = MagicMock()
            chunking.needs_chunking.return_value = False
            chunking.get_audio_duration.return_value = 2.0
            if duration is not None:
                chunking.get_audio_duration.side_effect = duration

            probe_answer = dict(side_effect=probe) if isinstance(probe, Exception) else dict(return_value=probe)
            with ExitStack() as patches:
                for target, kwargs in (
                    ("src.tasks.processing.VIDEO_RETENTION", dict(new=retention)),
                    ("src.tasks.processing.VIDEO_PASSTHROUGH_ASR", dict(new=False)),
                    ("src.tasks.processing.is_video_file", probe_answer),
                    ("src.tasks.processing.make_retained_video_seekable", {}),
                    ("src.tasks.processing.extract_audio_from_video", dict(side_effect=extract))
                    if ffmpeg_error is None else
                    ("src.tasks.processing.ffmpeg_extract_audio", dict(side_effect=ffmpeg_error)),
                    ("src.tasks.processing.get_codec_info", dict(return_value={"audio_codec": "aac"})),
                    ("src.services.transcription.get_connector", dict(return_value=connector)),
                    ("src.services.asr_config.default_profile_id", dict(return_value=None)),
                    ("src.services.storage.get_storage_service", dict(return_value=storage)),
                    ("src.tasks.processing.convert_if_needed", dict(return_value=MagicMock(was_converted=False))),
                    ("src.tasks.processing.chunking_service", dict(new=chunking)),
                    ("src.tasks.processing.llm_config.is_configured", dict(return_value=False)),
                    ("src.tasks.processing.ENABLE_INQUIRE_MODE", dict(new=False)),
                    ("src.tasks.processing.generate_title_task", {}),
                    ("src.tasks.processing.generate_summary_only_task", {}),
                ):
                    patches.enter_context(patch(target, **kwargs))
                try:
                    proc.transcribe_with_connector(app.app_context(), recording.id, result.source, filename,
                                                   time.time(), mime_type=mime_type)
                except Exception as error:
                    result.raised = error
            db.session.rollback()
            db.session.expire_all()
            result.row = db.session.get(Recording, recording.id)
            return result

        yield run

        db.session.rollback()
        for user_id, recording_id in made:
            ProcessingJob.query.filter_by(recording_id=recording_id).delete()
            Recording.query.filter_by(id=recording_id).delete()
            TranscriptionUsage.query.filter_by(user_id=user_id).delete()
            User.query.filter_by(id=user_id).delete()
        db.session.commit()
