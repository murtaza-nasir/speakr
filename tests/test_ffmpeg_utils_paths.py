"""FFmpeg helpers run on real files (src/utils/ffmpeg_utils.py).

Covered here, with FFmpeg itself on small generated files:
the MP3 conversion (output path, codec, channels, sample rate), the audio
taken out of a video in each target format and as a stream copy, the removal
or keeping of the video, the debug copy that PRESERVE_TEMP_AUDIO makes and
that an incognito request never gets, a video without audio (error, no file
left behind), the cut of a segment, the refusal of an unknown compression
codec, a failed MP3 remux leaving the file as it was, and the error for a
missing FFmpeg.

The timeout, the trim span and the fragmented MP4 remux have their own files
(test_ffmpeg_timeout.py, test_recording_trim.py, test_fragmented_mp4.py).

No rows are written. Files are made in a temporary directory.
"""

import os
import shutil
import subprocess

import pytest

from src.app import app
from src.utils import ffmpeg_utils as fu
from src.utils.ffprobe import get_codec_info


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True, capture_output=True)


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    """One of each source file, made once: a WAV tone, a video with AAC sound, a silent video."""
    root = tmp_path_factory.mktemp("ffmpeg_sources")
    tone, clip, silent = root / "tone.wav", root / "clip.mp4", root / "silent.mp4"
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-ar", "48000", "-ac", "2", str(tone))
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x64:rate=5:duration=3", "-f", "lavfi", "-i",
            "sine=frequency=440:duration=3", "-c:v", "mpeg4", "-c:a", "aac", "-shortest", str(clip))
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x64:rate=5:duration=1", "-c:v", "mpeg4", "-an", str(silent))
    return {"tone": str(tone), "clip": str(clip), "silent": str(silent)}


@pytest.fixture
def work(media, tmp_path):
    """copy(name): a private copy of a source file, so a test may consume it."""
    def copy(name):
        target = tmp_path / os.path.basename(media[name])
        shutil.copy(media[name], target)
        return str(target)

    with app.app_context():
        yield copy


def test_a_file_is_converted_to_mono_mp3_beside_the_source(work, tmp_path):
    source = work("tone")

    output = fu.convert_to_mp3(source, bitrate="64k", sample_rate="22050", channels=1)

    assert output == str(tmp_path / "tone.mp3")
    info = get_codec_info(output)
    assert (info["audio_codec"], info["channels"], info["sample_rate"]) == ("mp3", 1, "22050")
    assert info["duration"] == pytest.approx(3.0, abs=0.2)
    assert os.path.exists(source)


def test_a_conversion_writes_to_the_output_path_it_is_given(work, tmp_path):
    target = str(tmp_path / "elsewhere" / "named.mp3")
    os.makedirs(os.path.dirname(target))

    assert fu.convert_to_mp3(work("tone"), target, channels=2) == target

    assert get_codec_info(target)["channels"] == 2
    assert not os.path.exists(tmp_path / "tone.mp3")


@pytest.mark.parametrize("output_format,copy_stream,extension,mime,codec", [
    ("mp3", False, "mp3", "audio/mpeg", "mp3"),
    ("wav", False, "wav", "audio/wav", "pcm_s16le"),
    ("flac", False, "flac", "audio/flac", "flac"),
    ("opus", False, "opus", "audio/opus", "opus"),
    ("copy", False, "m4a", "audio/mp4", "aac"),
    ("mp3", True, "m4a", "audio/mp4", "aac"),
])
def test_the_audio_of_a_video_is_written_in_the_asked_format_and_the_video_removed(
        work, tmp_path, output_format, copy_stream, extension, mime, codec):
    video = work("clip")

    path, mime_type = fu.extract_audio_from_video(video, output_format=output_format, copy_stream=copy_stream)

    assert (path, mime_type) == (str(tmp_path / f"clip_audio.{extension}"), mime)
    info = get_codec_info(path)
    assert (info["audio_codec"], info["has_video"]) == (codec, False)
    assert info["duration"] == pytest.approx(3.0, abs=0.3)
    assert sorted(os.listdir(tmp_path)) == [f"clip_audio.{extension}"]


def test_the_video_is_kept_when_cleanup_is_not_asked(work, tmp_path):
    video = work("clip")
    fu.extract_audio_from_video(video, cleanup_original=False)
    assert sorted(os.listdir(tmp_path)) == ["clip.mp4", "clip_audio.mp3"]


@pytest.mark.parametrize("setting,allowed,expected", [
    ("true", True, ["clip_audio.mp3", "clip_audio_debug.mp3"]),
    ("TRUE", True, ["clip_audio.mp3", "clip_audio_debug.mp3"]),
    ("true", False, ["clip_audio.mp3"]),     # an incognito request never leaves the copy
    ("false", True, ["clip_audio.mp3"]),
    (None, True, ["clip_audio.mp3"]),
])
def test_the_debug_copy_of_extracted_audio_is_made_only_when_set_and_allowed(work, tmp_path, monkeypatch, setting,
                                                                            allowed, expected):
    if setting is None:
        monkeypatch.delenv("PRESERVE_TEMP_AUDIO", raising=False)
    else:
        monkeypatch.setenv("PRESERVE_TEMP_AUDIO", setting)

    fu.extract_audio_from_video(work("clip"), allow_debug_copy=allowed)

    assert sorted(os.listdir(tmp_path)) == expected
    if len(expected) == 2:
        assert get_codec_info(str(tmp_path / "clip_audio_debug.mp3"))["audio_codec"] == "mp3"


def test_a_video_without_audio_raises_an_error_and_leaves_only_the_video(work, tmp_path):
    video = work("silent")
    with pytest.raises(fu.FFmpegError) as raised:
        fu.extract_audio_from_video(video)
    assert not isinstance(raised.value, (fu.FFmpegNotFoundError, fu.FFmpegTimeoutError))
    assert str(raised.value).startswith("Audio extraction from silent.mp4 failed: ")
    assert sorted(os.listdir(tmp_path)) == ["silent.mp4"]


@pytest.mark.parametrize("source,codec", [("tone", "pcm_s16le"), ("clip", "aac")])
def test_a_segment_of_the_length_asked_is_cut_without_video(work, tmp_path, source, codec):
    output = str(tmp_path / ("segment.wav" if source == "tone" else "segment.m4a"))

    fu.extract_audio_segment(work(source), output, 1.0, 1.5)

    info = get_codec_info(output)
    assert (info["audio_codec"], info["has_video"]) == (codec, False)
    assert info["duration"] == pytest.approx(1.5, abs=0.15)


def test_compression_to_an_unknown_codec_is_refused_before_anything_is_written(work, tmp_path):
    source = work("tone")
    with pytest.raises(ValueError) as raised:
        fu.compress_audio(source, codec="wma")
    assert "Unsupported codec: wma" in str(raised.value)
    assert sorted(os.listdir(tmp_path)) == ["tone.wav"]


def test_a_failed_mp3_remux_leaves_the_file_as_it_was_and_no_temporary_file(work, tmp_path):
    broken = tmp_path / "broken.mp3"
    broken.write_bytes(b"this is not an mp3 file at all")
    with app.app_context():
        with pytest.raises(fu.FFmpegError):
            fu.remux_mp3_in_place(str(broken))
    assert os.listdir(tmp_path) == ["broken.mp3"]
    assert broken.read_bytes() == b"this is not an mp3 file at all"


def test_a_missing_ffmpeg_is_reported_as_not_found(work, tmp_path, monkeypatch):
    source = work("tone")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    with pytest.raises(fu.FFmpegNotFoundError) as raised:
        fu.convert_to_mp3(source)
    assert "FFmpeg not found" in str(raised.value)
    assert not os.path.exists(tmp_path / "tone.mp3")


def test_an_unknown_output_format_is_refused_by_name_and_the_video_kept(work, tmp_path):
    video = work("clip")
    with pytest.raises(ValueError, match="Unsupported output format: wma"):
        fu.extract_audio_from_video(video, output_format="wma")
    assert os.listdir(tmp_path) == ["clip.mp4"]


@pytest.mark.parametrize("audio_codec,extension,mime,written", [
    ("pcm_s16le", "wav", "audio/wav", "pcm_s16le"),   # copied into a WAV file
    ("pcm_s24le", "wav", "audio/wav", "pcm_s24le"),
    ("ac3", "mp3", "audio/mpeg", "mp3"),             # no container known for a copy: encoded as MP3
])
def test_a_stream_copy_of_audio_that_m4a_refuses_is_written_to_a_file_that_plays(
        tmp_path, audio_codec, extension, mime, written):
    video = tmp_path / "talk.mkv"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=64x64:rate=5:duration=2", "-f", "lavfi", "-i",
            "sine=frequency=440:duration=2", "-c:v", "mpeg4", "-c:a", audio_codec, "-shortest", str(video))

    with app.app_context():
        path, mime_type = fu.extract_audio_from_video(str(video), copy_stream=True)

    assert (path, mime_type) == (str(tmp_path / f"talk_audio.{extension}"), mime)
    info = get_codec_info(path)
    assert (info["audio_codec"], info["has_video"]) == (written, False)
    assert info["duration"] == pytest.approx(2.0, abs=0.3)
    assert os.listdir(tmp_path) == [f"talk_audio.{extension}"]
