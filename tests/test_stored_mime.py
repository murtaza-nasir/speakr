"""The stored MIME type follows the bytes, not the file name (#759).

An uploader picks the name, not the type: an MP3 named ``.flac`` was stored
and served as ``audio/flac``, and an AAC-only MP4 as ``video/mp4``. The type
comes from the probe, and the extension is the fallback only when the probe
has nothing usable.

The resolver tests stub the probe and need nothing installed. The upload test
encodes its file with ffmpeg and skips without it.
"""
import io
import os
import shutil
import subprocess
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db  # noqa: E402
from src.models import Recording  # noqa: E402
from src.utils.ffprobe import FFProbeError, get_codec_info  # noqa: E402
from src.utils.mime import stored_media_mime  # noqa: E402
from tests.audit_log_support import client_for, make_user, remove_users  # noqa: E402

app.config['WTF_CSRF_ENABLED'] = False
app.config['TESTING'] = True

MP3_CODEC_INFO = {'format_name': 'mp3', 'has_video': False,
                  'has_audio': True, 'audio_codec': 'mp3'}
MP4_AUDIO_ONLY_CODEC_INFO = {'format_name': 'mov,mp4,m4a,3gp,3g2,mj2', 'has_video': False,
                             'has_audio': True, 'audio_codec': 'aac'}

needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which('ffmpeg') and shutil.which('ffprobe')),
    reason='ffmpeg and ffprobe are not installed',
)


def _probe_fails(path, timeout=None):
    raise FFProbeError('ffprobe could not read the file')


def test_mp3_named_flac_is_audio_mpeg(tmp_path):
    """The probe reaches the type when a media-looking extension disagrees."""
    mislabelled = tmp_path / 'test.flac'
    mislabelled.write_bytes(b'\x00' * 64)
    with patch('src.utils.ffprobe.get_codec_info', return_value=MP3_CODEC_INFO):
        assert stored_media_mime(str(mislabelled)) == 'audio/mpeg'
        assert stored_media_mime(str(mislabelled), codec_info=MP3_CODEC_INFO) == 'audio/mpeg'


def test_audio_only_mp4_is_audio_mp4(tmp_path):
    """An MP4 with no video stream is audio/mp4; a retained video stays video."""
    path = tmp_path / 'test.mp4'
    path.write_bytes(b'\x00' * 64)
    with patch('src.utils.ffprobe.get_codec_info', return_value=MP4_AUDIO_ONLY_CODEC_INFO):
        assert stored_media_mime(str(path)) == 'audio/mp4'
        # Retention has already decided the file keeps its video stream.
        assert stored_media_mime(str(path), has_video=True) == 'video/mp4'
    # A pre-fetched probe is used as it is, without a second one.
    with patch('src.utils.ffprobe.get_codec_info', side_effect=AssertionError('probed again')):
        assert stored_media_mime(str(path), codec_info=MP4_AUDIO_ONLY_CODEC_INFO) == 'audio/mp4'
        assert stored_media_mime(str(path), codec_info=MP4_AUDIO_ONLY_CODEC_INFO,
                                 has_video=True) == 'video/mp4'


def test_probe_failure_falls_back_to_the_extension(tmp_path):
    """A broken or missing probe keeps the extension, as before."""
    mislabelled = tmp_path / 'test.flac'
    mislabelled.write_bytes(b'\x00' * 64)
    with patch('src.utils.ffprobe.get_codec_info', side_effect=_probe_fails):
        assert stored_media_mime(str(mislabelled)) == 'audio/flac'


def test_non_media_name_is_still_octet_stream(tmp_path):
    """A name the probe cannot back as media is not stored as a document."""
    page = tmp_path / 'test.html'
    page.write_bytes(b'<html></html>')
    with patch('src.utils.ffprobe.get_codec_info', side_effect=_probe_fails):
        assert stored_media_mime(str(page)) == 'application/octet-stream'


def test_unknown_container_falls_back_to_the_extension(tmp_path):
    """A container the resolver cannot name keeps the extension type."""
    mislabelled = tmp_path / 'test.flac'
    mislabelled.write_bytes(b'\x00' * 64)
    unknown = {'format_name': 'no-such-demuxer', 'has_video': False, 'has_audio': True}
    assert stored_media_mime(str(mislabelled), codec_info=unknown) == 'audio/flac'


def test_convert_job_stored_mime_follows_the_bytes(tmp_path):
    """The convert job stores the same type for the same bytes."""
    from src.services.upload_conversion import _stored_mime
    mislabelled = tmp_path / 'test.flac'
    mislabelled.write_bytes(b'\x00' * 64)
    with patch('src.utils.ffprobe.get_codec_info', return_value=MP3_CODEC_INFO):
        assert _stored_mime(str(mislabelled)) == 'audio/mpeg'
    with patch('src.utils.ffprobe.get_codec_info', side_effect=_probe_fails):
        assert _stored_mime(str(mislabelled)) == 'audio/flac'


@needs_ffmpeg
def test_upload_of_mp3_named_flac_is_stored_and_served_as_audio_mpeg(tmp_path):
    """The bytes decide the stored type and the served Content-Type (#759)."""
    mp3 = tmp_path / 'test.mp3'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                    'sine=frequency=440:duration=1', '-c:a', 'libmp3lame', str(mp3)],
                   check=True, capture_output=True)
    mislabelled = tmp_path / 'test.flac'
    shutil.copyfile(mp3, mislabelled)
    payload = mislabelled.read_bytes()

    created = []
    with app.app_context():
        owner = make_user(created)
        client = client_for(owner)
        try:
            response = client.post('/upload', content_type='multipart/form-data', data={
                'file': (io.BytesIO(payload), 'test.flac'),
            })
            assert response.status_code in (200, 201, 202), response.data
            rid = response.get_json()['id']
            stored = db.session.get(Recording, rid)
            assert stored is not None
            assert stored.mime_type == 'audio/mpeg', stored.mime_type

            download = client.get(f'/audio/{rid}?download=true')
            assert download.status_code == 200
            assert download.headers['Content-Type'] == 'audio/mpeg'
        finally:
            remove_users(created)
