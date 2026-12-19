"""The stored and served Content-Type follows the bytes, not the extension (#759).

An MP3 uploaded under a .flac name was stored and served as audio/flac, and
an audio-only MP4 as video/mp4. Upload and the convert job now use the
probe-driven resolver; the extension is the fallback when the probe fails.
"""
import io
import os
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.audit_log_support import app, client_for, make_user, remove_users  # noqa: E402
from src.database import db  # noqa: E402
from src.models import Recording  # noqa: E402
from src.services.storage import get_storage_service  # noqa: E402
from src.services.upload_conversion import _stored_mime  # noqa: E402
from src.utils.audio_conversion import convert_if_needed  # noqa: E402
from src.utils.ffprobe import FFProbeError, get_codec_info  # noqa: E402
from src.utils.mime import stored_media_mime  # noqa: E402

app.config["WTF_CSRF_ENABLED"] = False

pytestmark = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="ffmpeg and ffprobe are not installed",
)


def _ffmpeg(path, *args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    *args, str(path)], check=True, capture_output=True)
    return path


@pytest.fixture
def mp3_named_flac(tmp_path):
    mp3 = _ffmpeg(tmp_path / "test.mp3", "-c:a", "libmp3lame")
    copy = tmp_path / "test.flac"
    shutil.copy(mp3, copy)
    return copy


def test_mp3_named_flac_is_audio_mpeg(mp3_named_flac):
    path = str(mp3_named_flac)
    assert stored_media_mime(path, codec_info=get_codec_info(path)) == 'audio/mpeg'
    with app.app_context():
        # The convert job's type for a converted file
        assert _stored_mime(path) == 'audio/mpeg'


def test_an_uploaded_mp3_named_flac_is_stored_and_served_as_audio_mpeg(mp3_named_flac):
    created = []
    with app.app_context():
        owner = make_user(created, prefix='mime')
        try:
            client = client_for(owner)
            with patch("src.services.recording_ingestion.CONVERT_WORKERS", 0):
                response = client.post('/upload', data={'file': (io.BytesIO(mp3_named_flac.read_bytes()), 'test.flac')},
                                       content_type='multipart/form-data')
            assert response.status_code in (200, 202), response.get_data(as_text=True)
            rid = response.get_json()['id']
            db.session.expire_all()
            assert db.session.get(Recording, rid).mime_type == 'audio/mpeg'
            served = client.get(f'/audio/{rid}?download=true')
            assert served.headers['Content-Type'] == 'audio/mpeg'
            served.close()
        finally:
            storage = get_storage_service()
            for rec in Recording.query.filter_by(user_id=owner.id).all():
                storage.delete(rec.audio_path)
            remove_users(created)


def test_audio_only_mp4_is_audio_mp4(tmp_path):
    path = str(_ffmpeg(tmp_path / "test.mp4", "-c:a", "aac", "-vn"))
    assert stored_media_mime(path) == 'audio/mp4'
    assert stored_media_mime(path, has_video=True) == 'video/mp4'


def test_probe_failure_falls_back_to_the_extension():
    with patch("src.utils.ffprobe.get_codec_info", side_effect=FFProbeError("no probe")):
        assert stored_media_mime("test.flac") == 'audio/flac'
        assert stored_media_mime("test.html") == 'application/octet-stream'


def test_convert_if_needed_reports_the_bytes_for_an_unconverted_mp3_named_flac(mp3_named_flac):
    # The conversion result's type names its output file, so an output the
    # conversion left as it arrived reports the bytes, not the extension.
    path = str(mp3_named_flac)
    result = convert_if_needed(path, original_filename='test.flac',
                               codec_info=get_codec_info(path), delete_original=False)
    assert not result.was_converted
    assert result.mime_type == 'audio/mpeg'


def test_convert_if_needed_reports_the_bytes_when_the_original_is_preserved(mp3_named_flac):
    path = str(mp3_named_flac)
    specs = SimpleNamespace(preserve_original_audio=True, supported_codecs=None,
                            unsupported_codecs=None)
    result = convert_if_needed(path, original_filename='test.flac',
                               codec_info=get_codec_info(path), delete_original=False,
                               connector_specs=specs)
    assert not result.was_converted
    assert result.mime_type == 'audio/mpeg'


def test_convert_if_needed_reports_an_audio_only_mp4_as_audio_mp4(tmp_path):
    path = str(_ffmpeg(tmp_path / "test.mp4", "-c:a", "aac", "-vn"))
    result = convert_if_needed(path, original_filename='test.mp4',
                               codec_info=get_codec_info(path), delete_original=False)
    assert not result.was_converted
    assert result.mime_type == 'audio/mp4'


def test_a_correctly_named_file_keeps_the_type_of_its_extension(tmp_path):
    # The extension's name for the same format is kept: no visible change
    # for files whose name already matches their contents.
    assert stored_media_mime(str(_ffmpeg(tmp_path / "a.wav", "-c:a", "pcm_s16le"))) == 'audio/x-wav'
    assert stored_media_mime(str(_ffmpeg(tmp_path / "a.m4a", "-c:a", "aac"))) == 'audio/x-m4a'
    assert stored_media_mime(str(_ffmpeg(tmp_path / "a.mp3", "-c:a", "libmp3lame"))) == 'audio/mpeg'
