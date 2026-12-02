"""AAC is normalized for the ASR endpoint without the deprecated USE_ASR_ENDPOINT (#754).

The ASR endpoint connector declares the codecs it cannot take as they are,
so the conversion follows from the connector rather than from the legacy
``is_asr_endpoint`` flag, which is only set when ``USE_ASR_ENDPOINT=true``.
The cases use the real ffmpeg and ffprobe binaries.
"""
import shutil
import subprocess

import pytest

from src.app import app
from src.services.transcription.connectors.asr_endpoint import ASREndpointConnector
from src.utils.audio_conversion import convert_if_needed, get_codec_info

app.config["WTF_CSRF_ENABLED"] = False

pytestmark = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="ffmpeg and ffprobe are not installed",
)


def _ffmpeg(path, *args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args, str(path)], check=True, capture_output=True)
    return str(path)


@pytest.fixture(autouse=True)
def _target_mp3(monkeypatch):
    # A developer's .env must not change the expected target codec.
    monkeypatch.setattr("src.utils.audio_conversion.AUDIO_CODEC", "mp3")


def _connector_specs():
    return ASREndpointConnector({'base_url': 'http://asr.test:9000'}).SPECIFICATIONS


def _aac(tmp_path):
    return _ffmpeg(tmp_path / "in.m4a", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:a", "aac")


def _mp3(tmp_path):
    return _ffmpeg(tmp_path / "in.mp3", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:a", "libmp3lame")


def test_aac_is_converted_for_the_asr_endpoint_without_the_legacy_flag(tmp_path):
    path = _aac(tmp_path)
    with app.app_context():
        result = convert_if_needed(
            str(path),
            codec_info=get_codec_info(str(path)),
            connector_specs=_connector_specs(),
            delete_original=False,
        )
    assert result.was_converted is True
    assert result.original_codec == 'aac'
    assert result.final_codec == 'mp3'


def test_mp3_upload_is_left_alone(tmp_path):
    path = _mp3(tmp_path)
    with app.app_context():
        result = convert_if_needed(
            str(path),
            codec_info=get_codec_info(str(path)),
            connector_specs=_connector_specs(),
            delete_original=False,
        )
    assert result.was_converted is False


def test_aac_is_converted_by_the_legacy_flag_without_connector_specs(tmp_path):
    path = _aac(tmp_path)
    with app.app_context():
        result = convert_if_needed(
            str(path),
            codec_info=get_codec_info(str(path)),
            connector_specs=None,
            is_asr_endpoint=True,
            delete_original=False,
        )
    assert result.was_converted is True
    assert result.final_codec == 'mp3'
