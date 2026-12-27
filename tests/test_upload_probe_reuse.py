"""The upload and convert job reuse the upload probe instead of probing again.

PERF-7: one ffprobe payload answers codec info, duration, creation date and
the MP3 Xing header warning; the chunking check and the deferred convert job
read the probe already in hand.
"""

import json
import os
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from src.app import app
from src.audio_chunking import AudioChunkingService
from src.services import recording_ingestion
from src.services.recording_ingestion import IngestionOutcome, probe_upload
from src.services.upload_conversion import conversion_settings
from src.utils import ffprobe
from src.utils.audio_conversion import convert_if_needed, needs_conversion_for_upload
from src.utils.ffprobe import CodecInfo, FFProbeError, ProbeData, creation_date_from_probe
from tests.ingestion_char_support import media, needs_ffmpeg, world  # noqa: F401
from tests.recording_ingestion_support import PAYLOAD, _SourceWithHash, _codec, _run_mocked_ingest

MB = 1024 * 1024
WARNING = "[mp3 @ 0x1] Estimating duration from bitrate, this may be inaccurate\n"


class _FakeProcess:
    def __init__(self, out, err, returncode=0):
        self._out = out
        self._err = err
        self.returncode = returncode

    def communicate(self, timeout=None):
        return self._out, self._err

    def kill(self):
        pass


# --- raw probe payload and helpers -------------------------------------------

def test_probe_keeps_the_warning_log_beside_the_parsed_answer(monkeypatch):
    payload = {"format": {"format_name": "mp3"}, "streams": []}
    proc = _FakeProcess(json.dumps(payload).encode(), WARNING.encode())
    monkeypatch.setattr(ffprobe.subprocess, "Popen", lambda *args, **kwargs: proc)

    result = ffprobe.probe("memo.mp3")

    assert result == payload
    assert json.loads(json.dumps(result)) == payload
    assert result.stderr == WARNING


def test_probe_returns_a_non_object_answer_unchanged(monkeypatch):
    proc = _FakeProcess(b"[]", WARNING.encode())
    monkeypatch.setattr(ffprobe.subprocess, "Popen", lambda *args, **kwargs: proc)

    result = ffprobe.probe("memo.mp3")

    assert result == [] and type(result) is list


def test_get_codec_info_carries_the_probe_stderr_for_mp3_detection(monkeypatch):
    raw = ProbeData({
        "format": {"format_name": "mp3", "duration": "2.0", "bit_rate": "64000"},
        "streams": [{"codec_type": "audio", "codec_name": "mp3",
                     "sample_rate": "44100", "channels": 1}],
    }, stderr=WARNING)
    monkeypatch.setattr(ffprobe, "probe", lambda filename, timeout=None: raw)

    info = ffprobe.get_codec_info("memo.mp3")

    assert info == _codec()
    assert info.probe_data is raw and info.repaired is False
    assert ffprobe.mp3_duration_is_estimated_from_probe(info) is True
    assert ffprobe.mp3_duration_is_estimated_from_probe(CodecInfo(
        _codec(), probe_data=ProbeData({}, stderr=""))) is False
    assert ffprobe.mp3_duration_is_estimated_from_probe(_codec()) is None
    assert ffprobe.mp3_duration_is_estimated_from_probe(CodecInfo(
        _codec(), probe_data={"format": {}})) is None


MTIME = datetime(2021, 6, 7, 8, 9, 10)


@pytest.mark.parametrize("payload,expected", [
    ({"format": {"tags": {"creation_time": "2024-03-05T10:20:30Z"}}, "streams": []},
     datetime(2024, 3, 5, 10, 20, 30)),
    ({"format": {}, "streams": [{"tags": {"date": "2023-11-02"}}]},
     datetime(2023, 11, 2)),
])
def test_creation_date_from_probe_matches_get_creation_date(tmp_path, monkeypatch, payload, expected):
    path = tmp_path / "memo.mp3"
    path.write_bytes(b"media")
    monkeypatch.setattr(ffprobe, "probe", lambda filename, timeout=None: payload)

    assert creation_date_from_probe(payload, filename=str(path), use_file_mtime=False) == expected
    assert ffprobe.get_creation_date(str(path), use_file_mtime=False) == expected


def test_creation_date_from_probe_keeps_the_modification_time_fallback(tmp_path, monkeypatch):
    path = tmp_path / "plain.mp3"
    path.write_bytes(b"media")
    stamp = MTIME.replace(tzinfo=timezone.utc).timestamp()
    os.utime(path, (stamp, stamp))
    payload = {"format": {"tags": {}}, "streams": []}
    monkeypatch.setattr(ffprobe, "probe", lambda filename, timeout=None: payload)

    assert creation_date_from_probe(payload, filename=str(path)) == MTIME
    assert creation_date_from_probe(payload, filename=str(path), use_file_mtime=False) is None
    assert ffprobe.get_creation_date(str(path)) == MTIME
    assert ffprobe.get_creation_date(str(path), use_file_mtime=False) is None


# --- chunking checks ----------------------------------------------------------

def test_needs_chunking_reuses_a_known_duration(monkeypatch):
    monkeypatch.setenv("CHUNK_LIMIT", "100s")
    monkeypatch.setenv("ENABLE_CHUNKING", "true")
    monkeypatch.delenv("CHUNK_SIZE_MB", raising=False)
    svc = AudioChunkingService()
    with patch.object(svc, "get_audio_duration", side_effect=AssertionError("probed")), \
         patch("src.audio_chunking.os.path.getsize", return_value=2 * MB):
        assert svc.needs_chunking("/memo.mp3", known_duration=200.0) is True
        assert svc.needs_chunking("/memo.mp3", known_duration=50.0) is False
        assert svc.needs_chunking("/memo.mp3", known_duration=None) is True


def test_needs_chunking_reuses_a_known_file_size(monkeypatch):
    monkeypatch.setenv("CHUNK_LIMIT", "10MB")
    monkeypatch.setenv("ENABLE_CHUNKING", "true")
    monkeypatch.delenv("CHUNK_SIZE_MB", raising=False)
    svc = AudioChunkingService()
    with patch("src.audio_chunking.os.path.getsize", side_effect=AssertionError("stat")):
        assert svc.needs_chunking("/memo.mp3", file_size=20 * MB) is True
        assert svc.needs_chunking("/memo.mp3", file_size=2 * MB) is False


# --- MP3 Xing warning reuse ---------------------------------------------------

def test_needs_conversion_for_upload_reuses_the_probe_stderr_for_an_mp3(tmp_path):
    path = tmp_path / "memo.mp3"
    path.write_bytes(b"media")
    fields = _codec()
    fresh = MagicMock(return_value=False)
    with patch("src.utils.ffprobe.mp3_duration_is_estimated", fresh), \
         patch("src.utils.audio_conversion.AUDIO_COMPRESS_UPLOADS", False):
        assert needs_conversion_for_upload(
            str(path), codec_info=CodecInfo(fields, probe_data=ProbeData({}, stderr=WARNING))) is True
        assert needs_conversion_for_upload(
            str(path), codec_info=CodecInfo(fields, probe_data=ProbeData({}, stderr=""))) is False
    fresh.assert_not_called()


def test_needs_conversion_for_upload_falls_back_without_a_probe_log(tmp_path):
    path = tmp_path / "memo.mp3"
    path.write_bytes(b"media")
    fresh = MagicMock(return_value=True)
    with patch("src.utils.ffprobe.mp3_duration_is_estimated", fresh), \
         patch("src.utils.audio_conversion.AUDIO_COMPRESS_UPLOADS", False):
        assert needs_conversion_for_upload(str(path), codec_info=_codec()) is True
    fresh.assert_called_once_with(str(path))


def test_needs_conversion_for_upload_explicit_none_checks_the_file(tmp_path):
    path = tmp_path / "memo.mp3"
    path.write_bytes(b"media")
    info = CodecInfo(_codec(), probe_data=ProbeData({}, stderr=""))
    fresh = MagicMock(return_value=True)
    with patch("src.utils.ffprobe.mp3_duration_is_estimated", fresh), \
         patch("src.utils.audio_conversion.AUDIO_COMPRESS_UPLOADS", False):
        assert needs_conversion_for_upload(str(path), codec_info=info, mp3_estimated=None) is True
    fresh.assert_called_once_with(str(path))


def test_convert_if_needed_reuses_the_probe_stderr_for_the_mp3_remux(tmp_path):
    path = tmp_path / "memo.mp3"
    path.write_bytes(b"media")
    fresh = MagicMock(return_value=False)
    with patch("src.utils.ffprobe.mp3_duration_is_estimated", fresh), \
         patch("src.utils.ffmpeg_utils.remux_mp3_in_place") as remux, \
         patch("src.utils.audio_conversion.AUDIO_COMPRESS_UPLOADS", False), \
         patch("src.utils.audio_conversion.get_supported_codecs", return_value={"mp3"}), \
         patch("src.utils.audio_conversion._output_mime_type", return_value="audio/mpeg"):
        info = CodecInfo(_codec(), probe_data=ProbeData({}, stderr=WARNING))
        result = convert_if_needed(str(path), codec_info=info, delete_original=False)
    assert result.was_converted is False and result.output_path == str(path)
    remux.assert_called_once_with(str(path))
    fresh.assert_not_called()


def test_convert_if_needed_does_not_remux_when_the_probe_log_has_no_warning(tmp_path):
    path = tmp_path / "memo.mp3"
    path.write_bytes(b"media")
    fresh = MagicMock(return_value=True)
    with patch("src.utils.ffprobe.mp3_duration_is_estimated", fresh), \
         patch("src.utils.ffmpeg_utils.remux_mp3_in_place") as remux, \
         patch("src.utils.audio_conversion.AUDIO_COMPRESS_UPLOADS", False), \
         patch("src.utils.audio_conversion.get_supported_codecs", return_value={"mp3"}), \
         patch("src.utils.audio_conversion._output_mime_type", return_value="audio/mpeg"):
        info = CodecInfo(_codec(), probe_data=ProbeData({}, stderr=""))
        result = convert_if_needed(str(path), codec_info=info, delete_original=False)
    assert result.was_converted is False and result.output_path == str(path)
    remux.assert_not_called()
    fresh.assert_not_called()


# --- deferred conversion and ingestion ---------------------------------------

def test_conversion_settings_passes_known_duration_only_when_given(monkeypatch):
    chunker = MagicMock()
    chunker.needs_chunking.return_value = False
    monkeypatch.delenv("USE_ASR_ENDPOINT", raising=False)
    with patch("src.config.app_config.USE_NEW_TRANSCRIPTION_ARCHITECTURE", False), \
         patch("src.config.app_config.chunking_service", chunker):
        assert conversion_settings("memo.mp3") == (None, False)
        chunker.needs_chunking.assert_called_once_with("memo.mp3", False, None)
        chunker.needs_chunking.reset_mock()
        assert conversion_settings("memo.mp3", known_duration=42.0) == (None, False)
        chunker.needs_chunking.assert_called_once_with(
            "memo.mp3", False, None, known_duration=42.0)


def test_probe_upload_marks_a_repaired_probe_for_chunking(tmp_path):
    path = tmp_path / "rec.webm"
    path.write_bytes(b"x" * 100)
    info = CodecInfo(_codec(audio_codec="opus", format_name="matroska,webm"),
                     probe_data=ProbeData({}, stderr=""), repaired=True)
    with app.app_context(), \
         patch.object(recording_ingestion, "get_codec_info", side_effect=FFProbeError("EBML header not found")), \
         patch.object(recording_ingestion, "try_repair_malformed_webm", return_value=info):
        result = probe_upload(filepath=str(path), original_filename="rec.webm")
    assert result.codec_info is info and result.probe_error is None
    assert result.codec_info.repaired is True


def test_ingest_gate_reuses_the_probe_mp3_warning(tmp_path):
    info = CodecInfo(_codec(), probe_data=ProbeData({"format": {}, "streams": []}, stderr=WARNING))
    result, seen = _run_mocked_ingest(
        tmp_path, source=_SourceWithHash(PAYLOAD), codec_info=info, mp3_estimated=False)
    assert result == IngestionOutcome(status=202, body={"id": 42}, kind="created")
    assert seen["enqueue"]["conversion_deferred"] is True


def test_ingest_gate_uses_a_clean_probe_log_over_the_mp3_fallback(tmp_path):
    info = CodecInfo(_codec(), probe_data=ProbeData({"format": {}, "streams": []}, stderr=""))
    result, seen = _run_mocked_ingest(
        tmp_path, source=_SourceWithHash(PAYLOAD), codec_info=info, mp3_estimated=True)
    assert result == IngestionOutcome(status=202, body={"id": 42}, kind="created")
    assert seen["enqueue"]["conversion_deferred"] is False


def test_ingest_reads_the_creation_date_from_the_upload_probe(tmp_path):
    payload = ProbeData({"format": {"tags": {"creation_time": "2024-03-05T10:20:30Z"}},
                         "streams": []}, stderr="")
    info = CodecInfo(_codec(), probe_data=payload)
    result, seen = _run_mocked_ingest(
        tmp_path, source=_SourceWithHash(PAYLOAD), codec_info=info)
    assert result == IngestionOutcome(status=202, body={"id": 42}, kind="created")
    assert seen["store"]["meeting_date"] == datetime(2024, 3, 5, 10, 20, 30)


@needs_ffmpeg
def test_upload_passes_the_probed_duration_and_size_to_chunking(world, media, monkeypatch):
    monkeypatch.setenv("CHUNK_LIMIT", "100s")
    monkeypatch.setenv("ENABLE_CHUNKING", "true")
    monkeypatch.delenv("CHUNK_SIZE_MB", raising=False)
    original = AudioChunkingService.needs_chunking
    seen = []

    def spy(self, file_path, use_asr_endpoint=False, connector_specs=None, **kwargs):
        seen.append(kwargs)
        return original(self, file_path, use_asr_endpoint, connector_specs, **kwargs)

    with patch.object(AudioChunkingService, "needs_chunking", spy):
        response = world.post_upload(media["wav"], "memo.wav")
    assert response.status_code == 202, response.get_json()
    assert seen and seen[0]["file_size"] == len(media["wav"])
    assert seen[0]["known_duration"] == pytest.approx(2.0, abs=0.2)
