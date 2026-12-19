"""A downloaded recording keeps its original non-ASCII name (#755).

API v1 passed the name through secure_filename, which drops every non-ASCII
character, and the object-storage redirect built a bare filename="..." with no
RFC 5987 filename*. Both now send filename* with an ASCII fallback, the form
the transcript download already uses.
"""
import os
import sys
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.audit_log_support import (  # noqa: E402
    anonymous_client, api_token, app, bearer, make_recording, make_user, remove_users,
)
from src.services.storage.service import StorageService  # noqa: E402


@pytest.fixture
def owner():
    created = []
    with app.app_context():
        user = make_user(created, prefix='dlname')
        yield user
        remove_users(created)


def _params(header):
    """The filename and decoded filename* parameters of a Content-Disposition."""
    plain = header.split('filename=', 1)[1].split(';', 1)[0].strip().strip('"')
    star = None
    if "filename*=UTF-8''" in header:
        star = unquote(header.split("filename*=UTF-8''", 1)[1].split(';', 1)[0])
    return plain, star


def _download(owner, tmp_path, name):
    path = tmp_path / 'audio.mp3'
    path.write_bytes(b'audio bytes')
    recording = make_recording(owner, original_filename=name, audio_path=str(path),
                               mime_type='audio/mpeg', file_size=11)
    plain_token, _ = api_token(owner, scopes='["read"]')
    response = anonymous_client().get(f'/api/v1/recordings/{recording.id}/audio?download=true',
                                      headers=bearer(plain_token))
    assert response.status_code == 200
    assert response.get_data() == b'audio bytes'
    return recording, response.headers['Content-Disposition']


@pytest.mark.parametrize('name', ['Запись-стерео.mp3', 'case13_unicode-Запись-日本語.mp3', '会議.mp3'])
def test_unicode_original_filename_is_rfc5987_encoded(owner, tmp_path, name):
    with app.app_context():
        recording, header = _download(owner, tmp_path, name)
    plain, star = _params(header)
    assert star == name
    assert plain.isascii()
    assert plain == f'recording-{recording.id}.mp3'


def test_illegal_characters_are_removed_but_unicode_survives(owner, tmp_path):
    with app.app_context():
        _, header = _download(owner, tmp_path, 'a/b\\c:d"e|f?g*h\nЗапись.mp3')
    assert '\n' not in header and '\r' not in header
    plain, star = _params(header)
    assert plain.isascii()
    assert 'Запись' in star and star.endswith('.mp3')
    assert not any(c in star for c in '/\\"|?*:\r\n')


def test_ascii_name_is_unchanged(owner, tmp_path):
    with app.app_context():
        _, header = _download(owner, tmp_path, 'clip.mp3')
    assert _params(header) == ('clip.mp3', None)


def test_s3_presign_carries_the_unicode_disposition():
    recorded = {}

    class FakeS3:
        def presign_get_url(self, locator, **kwargs):
            recorded.update(kwargs)
            return 'https://s3.example/x'

    service = StorageService.__new__(StorageService)
    service.settings = SimpleNamespace(presign_ttl_seconds=60, presign_public_ttl_seconds=60)
    service.s3 = FakeS3()
    service.get_audio_delivery('s3://bucket/a.mp3', download=True, mime_type='audio/mpeg',
                               download_name='Запись-стерео.mp3', fallback_name='recording-7.mp3')
    plain, star = _params(recorded['response_content_disposition'])
    assert star == 'Запись-стерео.mp3'
    assert plain == 'recording-7.mp3'
