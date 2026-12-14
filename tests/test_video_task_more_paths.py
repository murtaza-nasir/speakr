"""More video branches of the transcription task
(src/tasks/processing.py: make_retained_video_seekable, extract_audio_from_video
through transcribe_with_connector, and the two extraction branches of the task).

Read from the stored row, from what the connector received and from the
calls to storage: a retained video whose check for fragments fails is left
as it is and the failure does not leave the function; extracted audio whose
duration cannot be read is transcribed and stored as usual; a video on a
server without FFmpeg ends FAILED with a fixed text that names no path; and
extracted audio that storage refuses leaves the type of the stored video.

The fixture ``task`` is the one of tests/test_video_task_paths.py: no FFmpeg
runs, and the probe, the extraction, the connector and storage are replaced.
tests/test_fragmented_mp4.py covers the remux itself and a file outside local
storage (test_downloaded_copy_or_s3_object_is_not_rewritten).

SHARED-DB: the fixture removes the user, recording, jobs and usage afterwards.
"""

import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import src.tasks.processing as proc
from src.app import app
from src.utils.ffmpeg_utils import FFmpegNotFoundError

from tests.test_video_task_paths import ORIGINAL, task  # noqa: F401  (fixture)


# --- the check of a retained video for fragments ---------------------------------------------------------

@pytest.mark.parametrize("failing", ["storage", "remux"])
def test_a_check_for_fragments_that_fails_leaves_the_retained_video_and_does_not_raise(tmp_path, failing):
    path = tmp_path / "obs.mp4"
    path.write_bytes(b"\x00" * 2048)
    recording = SimpleNamespace(id=1, audio_path="local://recordings/1/obs.mp4", file_size=100)
    storage = MagicMock()
    storage.resolve_local_filesystem_path.return_value = str(path)
    if failing == "storage":
        storage.resolve_local_filesystem_path.side_effect = RuntimeError("storage backend is not configured")
    remux = dict(side_effect=OSError(28, "No space left on device")) if failing == "remux" else dict(return_value=False)

    with app.app_context(), \
            patch("src.services.storage.get_storage_service", return_value=storage), \
            patch("src.utils.ffmpeg_utils.remux_fragmented_mp4_in_place", **remux) as remuxed:
        assert proc.make_retained_video_seekable(recording, str(path)) is False

    assert remuxed.call_count == (1 if failing == "remux" else 0)
    assert recording.file_size == 100
    assert path.read_bytes() == b"\x00" * 2048


# --- extracted audio whose duration cannot be read ---------------------------------------------------------

def _no_duration_of_the_extracted_audio(path):
    if path.endswith("_audio.mp3"):
        raise RuntimeError("ffprobe: moov atom not found")
    return 7.0


@pytest.mark.parametrize("retention", [True, False])
def test_extracted_audio_whose_duration_cannot_be_read_is_transcribed_and_stored_as_usual(task, retention):
    run = task(retention=retention, duration=_no_duration_of_the_extracted_audio)

    assert run.raised is None
    assert run.sent == [(run.audio, "talk_audio.mp3", "audio/mpeg")]
    assert run.row.transcription == "A transcript of the video."
    assert run.row.status != "FAILED" and run.row.error_message is None
    if retention:
        assert (run.row.audio_path, run.stored, run.deleted) == (ORIGINAL, [], [])
        assert run.row.mime_type == "video/mp4"
    else:
        key = f"recordings/{run.row.id}/talk_audio.mp3"
        assert (run.row.audio_path, run.stored, run.deleted) == (f"local://{key}", [key], [ORIGINAL])
        assert run.row.mime_type == "audio/mpeg"
    # The duration is then the one of the file the task was given
    assert run.row.audio_duration_seconds == 7.0
    assert not os.path.exists(run.audio)


# --- a server without FFmpeg -------------------------------------------------------------------------------

@pytest.mark.parametrize("retention", [True, False])
def test_a_video_on_a_server_without_ffmpeg_is_failed_with_a_text_that_names_no_path(task, retention):
    run = task(retention=retention, ffmpeg_error=FFmpegNotFoundError("FFmpeg not found at /usr/local/bin/ffmpeg"))

    assert str(run.raised) == "Audio conversion tool (FFmpeg) not found on server."
    assert run.row.status == "FAILED"
    assert run.row.error_message == "Audio extraction failed: Audio conversion tool (FFmpeg) not found on server."
    assert run.row.transcription is None
    assert run.sent == []
    assert run.row.audio_path == ORIGINAL
    assert (run.stored, run.deleted) == ([], [])
    assert os.path.exists(run.source)


# --- extracted audio that cannot be stored -----------------------------------------------------------------

@pytest.mark.xfail(strict=True, reason="storage refused the extracted audio: mime_type is set to the audio type "
                                       "while audio_path still names the video")
def test_extracted_audio_that_cannot_be_stored_leaves_the_type_of_the_stored_video(task):
    run = task(retention=False, upload_error=OSError("No space left on device"))

    assert run.row.audio_path == ORIGINAL
    # mime_type is the type the stored file is served and downloaded with
    assert not (run.row.mime_type or "").startswith("audio/")
