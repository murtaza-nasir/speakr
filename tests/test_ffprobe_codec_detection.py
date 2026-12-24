#!/usr/bin/env python3
"""
Test script for ffprobe codec detection functionality.

This script tests the codec-based detection system to ensure it correctly
identifies audio codecs, video files, and lossless formats. It generates real
media files with ffmpeg and probes them with the production ffprobe helpers in
src/utils/ffprobe.py — nothing is mocked. If ffmpeg/ffprobe are unavailable the
tests skip rather than passing vacuously.
"""

import os
import sys
import tempfile
import subprocess
from pathlib import Path

import pytest

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.utils.ffprobe import (
    get_codec_info,
    is_video_file,
    is_lossless_audio,
    get_duration,
)


def _ffmpeg_available():
    """Return True if both ffmpeg and ffprobe are runnable."""
    try:
        subprocess.run(['ffprobe', '-version'], capture_output=True, check=True)
        subprocess.run(['ffmpeg', '-version'], capture_output=True, check=True)
        return True
    except (FileNotFoundError, subprocess.CalledProcessError):
        return False


# Skip the whole module when ffmpeg/ffprobe are missing instead of passing silently.
pytestmark = pytest.mark.skipif(
    not _ffmpeg_available(),
    reason="ffmpeg/ffprobe not found; required for codec-detection tests",
)


def create_test_audio_file(codec, output_path, duration=1.0):
    """Create a test audio file with specific codec."""
    codec_map = {
        'mp3': ['ffmpeg', '-f', 'lavfi', '-i', f'sine=frequency=440:duration={duration}', '-acodec', 'libmp3lame', '-b:a', '128k', output_path],
        'aac': ['ffmpeg', '-f', 'lavfi', '-i', f'sine=frequency=440:duration={duration}', '-acodec', 'aac', '-b:a', '128k', output_path],
        'opus': ['ffmpeg', '-f', 'lavfi', '-i', f'sine=frequency=440:duration={duration}', '-acodec', 'libopus', '-b:a', '64k', output_path],
        'flac': ['ffmpeg', '-f', 'lavfi', '-i', f'sine=frequency=440:duration={duration}', '-acodec', 'flac', output_path],
        'pcm_s16le': ['ffmpeg', '-f', 'lavfi', '-i', f'sine=frequency=440:duration={duration}', '-acodec', 'pcm_s16le', '-ar', '44100', output_path],
        'vorbis': ['ffmpeg', '-f', 'lavfi', '-i', f'sine=frequency=440:duration={duration}', '-acodec', 'libvorbis', '-b:a', '128k', output_path],
    }

    if codec not in codec_map:
        raise ValueError(f"Unknown codec: {codec}")

    subprocess.run(codec_map[codec], check=True, capture_output=True)


def create_test_video_file(output_path, duration=1.0):
    """Create a test video file with audio."""
    subprocess.run([
        'ffmpeg', '-f', 'lavfi', '-i', f'testsrc=duration={duration}:size=320x240:rate=1',
        '-f', 'lavfi', '-i', f'sine=frequency=440:duration={duration}',
        '-acodec', 'aac', '-vcodec', 'libx264', '-pix_fmt', 'yuv420p',
        output_path
    ], check=True, capture_output=True)


def test_codec_detection():
    """The detected audio codec must match the codec the file was encoded with."""
    with tempfile.TemporaryDirectory() as tmpdir:
        test_files = {
            'mp3': 'test.mp3',
            'aac': 'test.m4a',
            'opus': 'test.opus',
            'flac': 'test.flac',
            'pcm_s16le': 'test.wav',
            'vorbis': 'test.ogg',
        }

        for codec, filename in test_files.items():
            filepath = os.path.join(tmpdir, filename)
            create_test_audio_file(codec, filepath)

            codec_info = get_codec_info(filepath)

            assert codec_info['has_audio'] is True, f"{filename}: audio stream not detected"
            assert codec_info['has_video'] is False, f"{filename}: unexpected video stream"
            assert codec_info['audio_codec'] == codec, (
                f"{filename}: expected codec {codec}, got {codec_info['audio_codec']}"
            )
            assert codec_info['duration'] is not None and codec_info['duration'] > 0, (
                f"{filename}: duration not detected"
            )


def test_video_detection():
    """A video file must be flagged as video; an audio-only file must not."""
    with tempfile.TemporaryDirectory() as tmpdir:
        video_path = os.path.join(tmpdir, 'test_video.mp4')
        audio_path = os.path.join(tmpdir, 'test_audio.mp3')

        create_test_video_file(video_path)
        create_test_audio_file('mp3', audio_path)

        video_info = get_codec_info(video_path)
        assert video_info['has_video'] is True, "video stream not detected in video file"
        assert video_info['has_audio'] is True, "audio stream not detected in video file"
        assert video_info['video_codec'] is not None
        assert is_video_file(video_path) is True, "video file not detected as video"

        audio_info = get_codec_info(audio_path)
        assert audio_info['has_video'] is False, "unexpected video stream in audio file"
        assert audio_info['has_audio'] is True
        assert audio_info['video_codec'] is None
        assert is_video_file(audio_path) is False, "audio file incorrectly detected as video"


def test_lossless_detection():
    """Lossless codecs must be reported as lossless; lossy codecs must not."""
    with tempfile.TemporaryDirectory() as tmpdir:
        test_cases = {
            'pcm_s16le': ('test.wav', True),
            'flac': ('test.flac', True),
            'mp3': ('test.mp3', False),
            'aac': ('test.m4a', False),
            'opus': ('test.opus', False),
        }

        for codec, (filename, expected_lossless) in test_cases.items():
            filepath = os.path.join(tmpdir, filename)
            create_test_audio_file(codec, filepath)

            assert is_lossless_audio(filepath) is expected_lossless, (
                f"{codec}: is_lossless_audio returned {not expected_lossless}, "
                f"expected {expected_lossless}"
            )


def test_misnamed_file():
    """Codec detection must rely on stream contents, not the file extension."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # An MP3 file deliberately named .wav must still be detected as mp3.
        wrong_name_path = os.path.join(tmpdir, 'actually_mp3.wav')
        create_test_audio_file('mp3', wrong_name_path)
        assert get_codec_info(wrong_name_path)['audio_codec'] == 'mp3', (
            "MP3 file misdetected because of .wav extension"
        )

        # A FLAC file deliberately named .mp3 must still be detected as flac.
        # ffmpeg would normally infer the muxer from the .mp3 extension, so
        # force the FLAC container explicitly to produce the misnamed file.
        wrong_name_path2 = os.path.join(tmpdir, 'actually_flac.mp3')
        subprocess.run([
            'ffmpeg', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1.0',
            '-acodec', 'flac', '-f', 'flac', wrong_name_path2
        ], check=True, capture_output=True)
        assert get_codec_info(wrong_name_path2)['audio_codec'] == 'flac', (
            "FLAC file misdetected because of .mp3 extension"
        )


def test_duration():
    """Extracted duration must match the encoded duration within tolerance."""
    with tempfile.TemporaryDirectory() as tmpdir:
        durations = [1.0, 2.5, 5.0]

        for expected_duration in durations:
            filepath = os.path.join(tmpdir, f'test_{expected_duration}s.mp3')
            create_test_audio_file('mp3', filepath, duration=expected_duration)

            detected_duration = get_duration(filepath)

            assert detected_duration is not None, (
                f"{expected_duration}s file: no duration detected"
            )
            # Allow 0.1s tolerance for encoder padding/priming variations.
            assert abs(detected_duration - expected_duration) < 0.1, (
                f"duration {detected_duration:.2f}s, expected {expected_duration}s"
            )


def main():
    """Run all tests standalone (without pytest)."""
    print("=" * 60)
    print("FFProbe Codec Detection Test Suite")
    print("=" * 60)

    if not _ffmpeg_available():
        print("\nffmpeg/ffprobe not found. Please install ffmpeg to run tests.\n")
        return 1

    tests = [
        test_codec_detection,
        test_video_detection,
        test_lossless_detection,
        test_conversion_check,
        test_misnamed_file,
        test_duration,
    ]

    failed = False
    for test in tests:
        try:
            test()
            print(f"PASS - {test.__name__}")
        except AssertionError as e:
            print(f"FAIL - {test.__name__}: {e}")
            failed = True
        except Exception as e:
            print(f"ERROR - {test.__name__}: {e}")
            failed = True

    print("=" * 60)
    print("Some tests failed." if failed else "All tests completed!")
    print("=" * 60)
    return 1 if failed else 0




def test_a_stream_with_no_sample_rate_or_channels_is_not_audio():
    """A file that is not audio can be misread as a FLAC stream with sample
    rate 0 and no channels (#530). That stream cannot be decoded."""
    from unittest.mock import patch
    phantom = {'format': {'format_name': 'flac'},
               'streams': [{'codec_type': 'audio', 'codec_name': 'flac',
                            'sample_rate': '0', 'channels': 0}]}
    with patch('src.utils.ffprobe.probe', return_value=phantom):
        info = get_codec_info('x.flac')
    assert info['has_audio'] is False
    assert info['audio_codec'] is None
    real = {'format': {'format_name': 'flac'},
            'streams': [{'codec_type': 'audio', 'codec_name': 'flac',
                         'sample_rate': '44100', 'channels': 2}]}
    with patch('src.utils.ffprobe.probe', return_value=real):
        info = get_codec_info('x.flac')
    assert info['has_audio'] is True
    assert info['audio_codec'] == 'flac'


@pytest.mark.skipif(not _ffmpeg_available(), reason="ffmpeg/ffprobe not available")
def test_a_real_flac_is_still_audio():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'tone.flac')
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1',
                        '-c:a', 'flac', path], check=True, capture_output=True)
        info = get_codec_info(path)
    assert info['has_audio'] is True
    assert info['audio_codec'] == 'flac'


def test_webm_without_container_duration_measures_packets(tmp_path, caplog):
    """A MediaRecorder-style WebM reports format duration N/A (#580)."""
    from src.audio_chunking import AudioChunkingService
    out = tmp_path / "clip.webm"
    pipe = subprocess.Popen(
        ['ffmpeg', '-hide_banner', '-loglevel', 'error',
         '-f', 'lavfi', '-i', 'testsrc=size=160x120:rate=10:duration=2',
         '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2',
         '-f', 'matroska', 'pipe:1'], stdout=subprocess.PIPE)
    subprocess.run(
        ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-i', 'pipe:0',
         '-c:v', 'libvpx', '-c:a', 'libopus', '-f', 'webm', '-live', '1', str(out)],
        stdin=pipe.stdout, check=True)
    pipe.wait()
    fmt = subprocess.run(
        ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
         '-of', 'default=noprint_wrappers=1:nokey=1', str(out)],
        capture_output=True, text=True, check=True).stdout.strip()
    if fmt != 'N/A':
        pytest.skip(f"this ffmpeg wrote a container duration ({fmt})")

    duration = AudioChunkingService().get_audio_duration(str(out))
    assert duration == pytest.approx(2.0, abs=0.1)
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


def test_packet_scan_without_timeout_uses_the_probe_default_bound(monkeypatch):
    """No timeout (or an explicit None) falls back to the format probe bound."""
    import io

    from src.utils import ffprobe

    timeouts = []

    class _FakeProcess:
        def __init__(self):
            self.stdout = io.BytesIO(b"1.0\n2.5\nN/A\nnot-a-time\n")
            self.returncode = None

        def wait(self, timeout=None):
            timeouts.append(timeout)
            self.returncode = 0
            return 0

        def kill(self):
            pass

        def poll(self):
            return self.returncode

    monkeypatch.setattr(ffprobe.subprocess, "Popen", lambda *args, **kwargs: _FakeProcess())
    monkeypatch.setenv("FFPROBE_TIMEOUT_SECONDS", "15")
    assert ffprobe._get_duration_from_packets("clip.webm") == 2.5
    assert ffprobe._get_duration_from_packets("clip.webm", timeout=None) == 2.5
    assert ffprobe._get_duration_from_packets("clip.webm", timeout=3) == 2.5
    monkeypatch.setenv("FFPROBE_TIMEOUT_SECONDS", "not-a-number")
    assert ffprobe._get_duration_from_packets("clip.webm") == 2.5
    assert timeouts == [15, 15, 3, 60]


def test_packet_scan_timeout_kills_hanging_ffprobe(tmp_path, monkeypatch):
    """A stub ffprobe that never exits is killed and reaped at the bound."""
    import signal
    import time

    from src.utils.ffprobe import _get_duration_from_packets

    pid_file = tmp_path / "ffprobe.pid"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "ffprobe"
    stub.write_text(f"#!/bin/sh\necho $$ > '{pid_file}'\nexec sleep 30\n")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    def pid_alive(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    pids = []
    alive_after = []
    try:
        for _ in range(3):
            started = time.monotonic()
            result = _get_duration_from_packets(str(tmp_path / "clip.webm"), timeout=1)
            elapsed = time.monotonic() - started
            assert result is None
            assert elapsed < 10
            pid = int(pid_file.read_text().strip())
            pids.append(pid)
            alive_after.append(pid_alive(pid))
    finally:
        for pid in pids:
            if pid_alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
    assert alive_after == [False, False, False]
