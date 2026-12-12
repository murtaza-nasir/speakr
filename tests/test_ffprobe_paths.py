"""ffprobe helpers on real files and on prepared ffprobe output (src/utils/ffprobe.py).

Covered here:
the recording date read from the tags of a file (format tag, stream tag,
unreadable tag), the fall back to the file's modification time in UTC and its
absence when not asked, the date formats of media metadata, the answers of
the audio helpers for a file that cannot be probed (not audio, no codec, not
lossless, conversion attempted, no duration), the conversion decision for a
video and for a file without audio, the fields of ffprobe output that are
missing or not numbers, an ffprobe answer that is not JSON, an unreadable
FFPROBE_TIMEOUT_SECONDS, and the MP3 header check without ffprobe.

Codec detection on real files is in test_ffprobe_codec_detection.py.

No rows are written. Files are made in a temporary directory.
"""

import json
import os
import stat
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from src.utils import ffprobe as fp


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True, capture_output=True)


def _tone(path, *options):
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=1", *options, str(path))
    return str(path)


@pytest.fixture
def not_media(tmp_path):
    path = tmp_path / "empty.bin"
    path.write_bytes(b"")
    return str(path)


@pytest.fixture
def fake_ffprobe(tmp_path, monkeypatch):
    """answer(text): put an ffprobe on PATH that prints that text and succeeds."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    out = tmp_path / "ffprobe-answer.txt"

    def answer(payload):
        out.write_text(payload if isinstance(payload, str) else json.dumps(payload))
        script = bin_dir / "ffprobe"
        script.write_text(f'#!/bin/sh\ncat "{out}"\n')
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    return answer


# --------------------------------------------------------------------------- #
# Recording date
# --------------------------------------------------------------------------- #

MTIME = datetime(2021, 6, 7, 8, 9, 10)


def _set_mtime(path, moment=MTIME):
    stamp = moment.replace(tzinfo=timezone.utc).timestamp()
    os.utime(path, (stamp, stamp))


@pytest.mark.parametrize("name,options,expected", [
    ("made.m4a", ["-metadata", "creation_time=2024-03-05T10:20:30Z"], datetime(2024, 3, 5, 10, 20, 30)),
    ("dated.mp3", ["-metadata", "date=2023-11-02"], datetime(2023, 11, 2)),
    # An Ogg file has its tags on the audio stream, not on the container
    ("stream.ogg", ["-metadata", "date=2022-01-02 03:04:05", "-c:a", "libvorbis"], datetime(2022, 1, 2, 3, 4, 5)),
    ("vague.mp3", ["-metadata", "date=sometime last spring"], MTIME),
    ("plain.wav", [], MTIME),
])
def test_the_recording_date_is_read_from_the_tags_before_the_modification_time(tmp_path, name, options, expected):
    path = _tone(tmp_path / name, *options)
    _set_mtime(path)
    assert fp.get_creation_date(path) == expected


@pytest.mark.parametrize("name,options", [("vague.mp3", ["-metadata", "date=sometime last spring"]), ("plain.wav", [])])
def test_a_file_without_a_readable_date_has_none_when_the_modification_time_is_not_wanted(tmp_path, name, options):
    path = _tone(tmp_path / name, *options)
    assert fp.get_creation_date(path, use_file_mtime=False) is None


@pytest.mark.parametrize("use_mtime,expected", [(True, MTIME), (False, None)])
def test_a_file_that_cannot_be_probed_has_its_modification_time_or_no_date(not_media, use_mtime, expected):
    _set_mtime(not_media)
    assert fp.get_creation_date(not_media, use_file_mtime=use_mtime) == expected


def test_the_modification_time_is_given_in_utc_whatever_the_server_zone(tmp_path, monkeypatch):
    import time
    path = _tone(tmp_path / "plain.wav")
    _set_mtime(path)
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        assert fp.get_creation_date(path) == MTIME
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.parametrize("text,expected", [
    ("2024-03-05T10:20:30.123456Z", datetime(2024, 3, 5, 10, 20, 30, 123456)),
    ("2024-03-05T10:20:30Z", datetime(2024, 3, 5, 10, 20, 30)),
    ("2024-03-05T10:20:30.5+0200", datetime(2024, 3, 5, 10, 20, 30, 500000, tzinfo=timezone(timedelta(hours=2)))),
    ("2024-03-05T10:20:30-0500", datetime(2024, 3, 5, 10, 20, 30, tzinfo=timezone(timedelta(hours=-5)))),
    ("2024-03-05T10:20:30.250", datetime(2024, 3, 5, 10, 20, 30, 250000)),
    ("2024-03-05T10:20:30", datetime(2024, 3, 5, 10, 20, 30)),
    ("  2024-03-05 10:20:30  ", datetime(2024, 3, 5, 10, 20, 30)),
    ("2024/03/05 10:20:30", datetime(2024, 3, 5, 10, 20, 30)),
    ("2024-03-05", datetime(2024, 3, 5)),
    ("2024/03/05", datetime(2024, 3, 5)),
    ("25-12-2023 18:30:00", datetime(2023, 12, 25, 18, 30)),
    ("25/12/2023 18:30:00", datetime(2023, 12, 25, 18, 30)),
    ("20240305", datetime(2024, 3, 5)),
    ("", None),
    (None, None),
    ("sometime last spring", None),
    ("2024", None),
])
def test_the_date_formats_of_media_metadata_are_parsed(text, expected):
    assert fp._parse_date_string(text) == expected


# --------------------------------------------------------------------------- #
# A file that cannot be probed, and the conversion decision
# --------------------------------------------------------------------------- #

def test_a_file_that_cannot_be_probed_is_no_audio_and_is_sent_to_conversion(not_media):
    assert fp.is_audio_file(not_media) is False
    assert fp.is_video_file(not_media) is False
    assert fp.get_audio_codec(not_media) is None
    assert fp.is_lossless_audio(not_media) is False
    assert fp.get_duration(not_media) is None
    assert fp.needs_audio_conversion(not_media, ["mp3"]) == (True, None)


def _info(**fields):
    return {"audio_codec": None, "video_codec": None, "has_video": False, "has_audio": False,
            "format_name": None, "duration": None, "sample_rate": None, "channels": None, "bit_rate": None, **fields}


@pytest.mark.parametrize("info,supported,expected", [
    (_info(has_video=True, has_audio=True, audio_codec="aac", video_codec="h264"), ["aac"], (True, "aac")),
    (_info(has_video=True, video_codec="h264"), ["aac"], (True, None)),
    (_info(), ["aac"], (False, None)),
    (_info(has_audio=True, audio_codec="aac"), ["aac", "mp3"], (False, "aac")),
    (_info(has_audio=True, audio_codec="opus"), ["aac", "mp3"], (True, "opus")),
])
def test_conversion_is_needed_for_a_video_and_an_unsupported_codec_and_not_for_a_file_without_audio(
        info, supported, expected):
    assert fp.needs_audio_conversion("unused.bin", supported, codec_info=info) == expected


def test_the_duration_is_none_when_neither_the_container_nor_the_packets_give_one(tmp_path):
    assert fp.get_duration(str(tmp_path / "absent.webm"), codec_info=_info(has_audio=True)) is None


# --------------------------------------------------------------------------- #
# Fields of ffprobe output
# --------------------------------------------------------------------------- #

def test_an_audio_stream_without_rate_and_channel_fields_is_audio_and_one_with_unreadable_fields_is_not(
        fake_ffprobe, tmp_path):
    fake_ffprobe({"format": {"format_name": "ogg", "duration": "N/A", "bit_rate": "N/A"}, "streams": [
        {"codec_type": "audio", "codec_name": "ghost", "sample_rate": "N/A", "channels": 2},
        {"codec_type": "audio", "codec_name": "phantom", "sample_rate": "44100", "channels": "none"},
        {"codec_type": "audio", "codec_name": "vorbis"},
        {"codec_type": "audio", "codec_name": "second", "sample_rate": "8000", "channels": 1},
    ]})

    info = fp.get_codec_info(str(tmp_path / "any.ogg"))

    assert info == {"audio_codec": "vorbis", "video_codec": None, "has_video": False, "has_audio": True,
                    "format_name": "ogg", "duration": None, "sample_rate": None, "channels": None, "bit_rate": None}


def test_the_duration_and_bit_rate_of_the_container_are_read_as_numbers(fake_ffprobe, tmp_path):
    fake_ffprobe({"format": {"format_name": "mp3", "duration": "12.5", "bit_rate": "64000"}, "streams": []})
    info = fp.get_codec_info(str(tmp_path / "any.mp3"))
    assert (info["duration"], info["bit_rate"], info["has_audio"]) == (12.5, 64000, False)


def test_an_ffprobe_answer_that_is_not_json_is_a_probe_error_about_the_file(fake_ffprobe, tmp_path):
    fake_ffprobe("this is not json")
    with pytest.raises(fp.FFProbeError) as raised:
        fp.probe(str(tmp_path / "any.mp3"))
    assert str(raised.value).startswith("Failed to parse ffprobe output: ")
    assert fp.probe_rejected_input(raised.value) is True


@pytest.mark.parametrize("value", ["soon", ""])
def test_an_unreadable_timeout_setting_does_not_stop_a_probe(tmp_path, monkeypatch, value):
    path = _tone(tmp_path / "tone.mp3", "-c:a", "libmp3lame")
    monkeypatch.setenv("FFPROBE_TIMEOUT_SECONDS", value)
    assert fp.probe(path)["format"]["format_name"] == "mp3"
    assert fp.mp3_duration_is_estimated(path) is False


def test_the_mp3_header_check_answers_no_when_ffprobe_is_missing(tmp_path, monkeypatch):
    path = _tone(tmp_path / "tone.mp3", "-c:a", "libmp3lame")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert fp.mp3_duration_is_estimated(path) is False
