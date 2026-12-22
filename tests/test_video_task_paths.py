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
from unittest.mock import patch

import pytest

import src.tasks.processing as proc
from src.app import app
from src.utils.ffprobe import FFProbeError


from tests.video_pipeline_support import ORIGINAL, Run, task  # noqa: F401  (fixture)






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
