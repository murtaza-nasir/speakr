"""Video branches of the transcription task that no test reached
(src/tasks/processing.py, transcribe_with_connector and extract_audio_from_video).

Read from the stored row, from what the connector received and from the
calls to storage and to FFmpeg: a video the probe could not read is
recognised by its type; a video whose audio cannot be extracted ends FAILED
with the reason and stays stored; extracted audio that cannot be stored is
still transcribed and the video stays the stored media; and the extraction
copies the audio stream, with compression off, only when the codec is one
the services read.

No FFmpeg runs here: the probe, the extraction, the conversion check, the
connector, storage and the follow-up steps are replaced.
tests/test_video_retention.py and tests/test_video_passthrough.py cover the
same task on a real video when every step works.

SHARED-DB: the user, recording, jobs and usage are removed afterwards.
"""

import os
import time
from contextlib import ExitStack
from dataclasses import dataclass, field
from unittest.mock import MagicMock, patch

import pytest

import src.tasks.processing as proc
from src.app import app, db
from src.models import ProcessingJob, Recording, User
from src.models.transcription_usage import TranscriptionUsage
from src.services.transcription.base import ConnectorSpecifications, TranscriptionResponse
from src.utils.ffprobe import FFProbeError

from tests.support import make_user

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


# --- a file the probe could not read -----------------------------------------------------------------

@pytest.mark.parametrize("filename,mime_type,video", [
    ("talk.mov", None, True),                       # the type of the file name
    ("upload.bin", "video/mp4", True),              # the type the upload was stored with
    ("upload.bin", "video/x-matroska", True),
    ("talk.mkv", None, True),                       # no type is guessed for .mkv: the extension decides
    ("talk.m4v", None, True),
    ("talk.webm", None, False),                     # a browser recording is audio in WebM
    ("talk.mkv", "audio/x-matroska", False),        # a stored type is not overruled by the name
    ("talk.mp3", None, False),
    ("upload.bin", "audio/ogg", False),
    ("upload.bin", None, False),
])
def test_a_file_the_probe_could_not_read_is_a_video_when_its_type_says_so(task, filename, mime_type, video):
    run = task(filename=filename, mime_type=mime_type, probe=FFProbeError("ffprobe timed out"))

    assert run.raised is None
    assert [path for path, _ in run.extracted] == ([run.source] if video else [])
    assert [path for path, _, _ in run.sent] == [run.audio if video else run.source]
    assert run.row.transcription == "A transcript of the video."


# --- a video whose audio cannot be extracted -----------------------------------------------------------

@pytest.mark.parametrize("retention", [True, False])
def test_a_video_whose_audio_cannot_be_extracted_is_failed_with_the_reason_and_stays_stored(task, retention):
    error = RuntimeError("Output file does not contain any stream")
    run = task(retention=retention, extract_error=error)

    assert run.raised is error
    assert run.row.status == "FAILED"
    assert run.row.error_message == "Audio extraction failed: Output file does not contain any stream"
    assert run.row.transcription is None
    assert run.sent == []
    # The video is what the user still has
    assert run.row.audio_path == ORIGINAL
    assert (run.stored, run.deleted) == ([], [])
    assert os.path.exists(run.source)


@pytest.mark.parametrize("retention", [True, False])
def test_the_reason_of_a_failed_extraction_is_stored_once_and_without_the_output_of_ffmpeg(task, retention):
    from src.utils.ffmpeg_utils import FFmpegError

    run = task(retention=retention, ffmpeg_error=FFmpegError(
        "ffmpeg version n8.1.3 Copyright (c) 2000-2026 the FFmpeg developers\n"
        "Error opening input file /tmp/tmpabc.mp4.\nInvalid data found when processing input"))

    assert run.row.status == "FAILED"
    assert run.row.error_message.count("Audio extraction failed") == 1
    assert "ffmpeg version" not in run.row.error_message
    assert "Invalid data found when processing input" in run.row.error_message


# --- extracted audio that cannot be stored -------------------------------------------------------------

def test_extracted_audio_that_cannot_be_stored_is_transcribed_and_the_video_stays_the_stored_media(task):
    run = task(retention=False, upload_error=OSError("No space left on device"))

    assert run.raised is None
    assert run.sent == [(run.audio, "talk_audio.mp3", "audio/mpeg")]
    assert run.row.transcription == "A transcript of the video."
    assert run.row.status != "FAILED" and run.row.error_message is None
    # Never the path of the temporary file, which is removed after the transcription
    assert run.row.audio_path == ORIGINAL
    assert run.deleted == []
    assert not os.path.exists(run.audio)


# --- how the audio is taken out of the video ---------------------------------------------------------------

@pytest.mark.parametrize("compress,codec,expected", [
    (False, "aac", dict(output_format="copy", copy_stream=True)),
    (False, "ac3", dict(output_format="mp3", bitrate="64k", copy_stream=False)),
    (False, None, dict(output_format="mp3", bitrate="64k", copy_stream=False)),
    (False, FFProbeError("ffprobe timed out"), dict(output_format="mp3", bitrate="64k", copy_stream=False)),
])
def test_without_compression_the_audio_stream_is_copied_when_its_codec_is_supported(compress, codec, expected):
    probe = dict(side_effect=codec) if isinstance(codec, Exception) else dict(return_value={"audio_codec": codec})
    with app.app_context(), \
            patch.object(proc, "AUDIO_COMPRESS_UPLOADS", compress), \
            patch.object(proc, "AUDIO_CODEC", "mp3"), patch.object(proc, "AUDIO_BITRATE", "64k"), \
            patch.object(proc, "get_codec_info", **probe), \
            patch.object(proc, "ffmpeg_extract_audio", return_value=("/tmp/x_audio.m4a", "audio/mp4")) as ffmpeg:
        assert proc.extract_audio_from_video("/tmp/x.mp4", cleanup_original=False,
                                             allow_debug_copy=False) == ("/tmp/x_audio.m4a", "audio/mp4")
    assert ffmpeg.call_count == 1
    assert ffmpeg.call_args.args == ("/tmp/x.mp4",)
    assert ffmpeg.call_args.kwargs == dict(expected, cleanup_original=False, allow_debug_copy=False)
