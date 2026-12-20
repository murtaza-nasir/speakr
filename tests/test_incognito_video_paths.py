"""Incognito transcription of a video when the probe or FFmpeg fails
(src/tasks/processing.py, transcribe_incognito).

A probe that did not finish says nothing about the file, so a video is then
recognised by the extension of its name and its audio is extracted; a file
the probe read and rejected is never treated as a video. A missing FFmpeg and
an extraction that ran out of time are answered with their own code, which
the route translates, and with a fixed message.

tests/test_incognito_settings.py covers an extraction that FFmpeg refuses
(audio_decode_failed) and tests/test_video_passthrough.py a video whose probe
works.
"""

import os
from unittest.mock import MagicMock, patch

import pytest

import src.tasks.processing as proc
from src.app import app
from src.utils.ffmpeg_utils import FFmpegNotFoundError, FFmpegTimeoutError
from src.utils.ffprobe import FFProbeError, FFProbeNotFoundError, FFProbeTimeoutError

from tests.support import needs_ffmpeg
from tests.video_pipeline_support import make_audio, make_video, run_incognito_video


# --- a probe that fails ----------------------------------------------------------------------------------

@needs_ffmpeg
@pytest.mark.parametrize("make,name,probe_error,extracted", [
    (make_video, "talk.webm", FFProbeTimeoutError("ffprobe timed out after 10 seconds"), True),
    (make_video, "TALK.WEBM", FFProbeNotFoundError("ffprobe not found"), True),
    (make_audio, "talk.mp3", FFProbeTimeoutError("ffprobe timed out after 10 seconds"), False),
    # ffprobe read the file and rejected it: the name does not make it a video
    (make_video, "talk.webm", FFProbeError("Invalid data found when processing input"), False),
])
def test_a_video_whose_probe_did_not_finish_is_recognised_by_its_name(tmp_path, make, name, probe_error, extracted):
    path = make(tmp_path / name)
    with patch.object(proc, "get_codec_info", side_effect=probe_error):
        run = run_incognito_video(path, passthrough=False)

    if extracted:
        assert run.extract_kwargs == [{"cleanup_original": False, "allow_debug_copy": False}]
        assert run.sent_paths == run.extracted and run.sent_path != path
        assert not os.path.exists(run.sent_path)   # the extracted audio is removed afterwards
    else:
        assert run.extract_kwargs == []
        assert run.sent_paths == [path]
    assert os.path.exists(path)


# --- FFmpeg missing, or out of time ---------------------------------------------------------------------------

@pytest.mark.parametrize("ffmpeg_error,code,message", [
    (FFmpegNotFoundError("FFmpeg not found at /usr/local/bin/ffmpeg"), "audio_converter_missing",
     "Audio conversion tool (FFmpeg) not found on server."),
    (FFmpegTimeoutError("ffmpeg -i /tmp/tmpabc.mp4 timed out after 3600 seconds"), "audio_conversion_timeout",
     "Audio conversion timed out."),
])
def test_an_extraction_without_ffmpeg_or_out_of_time_is_answered_with_its_own_code(tmp_path, ffmpeg_error, code,
                                                                                    message):
    video = tmp_path / "a.mp4"
    video.write_bytes(b"\x00" * 2048)
    connector = MagicMock(PROVIDER_NAME="test", supports_diarization=False)
    registry = MagicMock()
    registry.get_active_connector.return_value = connector
    with app.app_context(), \
            patch("src.services.transcription.registry.get_registry", return_value=registry), \
            patch.object(proc, "get_codec_info", return_value={"has_video": True, "has_audio": True,
                                                              "audio_codec": "aac"}), \
            patch.object(proc, "VIDEO_PASSTHROUGH_ASR", False), \
            patch.object(proc, "ffmpeg_extract_audio", side_effect=ffmpeg_error) as ffmpeg:
        result = proc.transcribe_incognito(str(video), "a.mp4", language="")

    assert ffmpeg.call_count == 1
    assert (result["error"], result["error_code"]) == (message, code)
    assert result["transcription"] is None
    assert connector.transcribe.call_count == 0
    assert video.exists()


def test_an_extraction_that_fails_outside_ffmpeg_is_answered_without_the_text_of_the_error(tmp_path):
    video = tmp_path / "a.mp4"
    video.write_bytes(b"\x00" * 2048)
    connector = MagicMock(PROVIDER_NAME="test", supports_diarization=False)
    registry = MagicMock()
    registry.get_active_connector.return_value = connector
    with app.app_context(), \
            patch("src.services.transcription.registry.get_registry", return_value=registry), \
            patch.object(proc, "get_codec_info", return_value={"has_video": True, "has_audio": True}), \
            patch.object(proc, "VIDEO_PASSTHROUGH_ASR", False), \
            patch.object(proc, "extract_audio_from_video",
                         side_effect=PermissionError(13, "Permission denied", "/tmp/tmpabc_audio.mp3")):
        result = proc.transcribe_incognito(str(video), "a.mp4", language="")

    assert result["error"] == "Could not extract audio from the uploaded file."
    assert result["error_type"] == "extraction"
    assert result["transcription"] is None
    assert connector.transcribe.call_count == 0
