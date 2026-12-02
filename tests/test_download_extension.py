"""A downloaded recording ends in the extension of the format stored (#762).

Both download routes took the extension from original_filename, which a
conversion never changes, so a FLAC stored as MP3 downloaded as .flac and a
WebM stored as MP3 as .webm. The extension now follows the stored type; an
extension that already matches is kept as written, and the stem is unchanged.
"""
import json
import os
import sys
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.audit_log_support import (  # noqa: E402
    anonymous_client, api_token, app, bearer, client_for, make_recording, make_user,
    remove_users,
)
import src.api.api_v1 as api_v1_module  # noqa: E402
import src.api.recordings as recordings_module  # noqa: E402
from src.services.storage.service import StorageService  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def owner():
    created = []
    with app.app_context():
        user = make_user(created, prefix='dlext')
        yield user
        remove_users(created)


def _params(header):
    """The filename and decoded filename* parameters of a Content-Disposition."""
    plain = header.split('filename=', 1)[1].split(';', 1)[0].strip().strip('"')
    star = None
    if "filename*=UTF-8''" in header:
        star = unquote(header.split("filename*=UTF-8''", 1)[1].split(';', 1)[0])
    return plain, star


def _stored(owner, tmp_path, original, stored='20260101_besprechung.mp3', mime='audio/mpeg',
            title='Besprechung'):
    path = tmp_path / stored
    path.write_bytes(b'audio bytes')
    return make_recording(owner, original_filename=original, audio_path=str(path),
                          mime_type=mime, file_size=11, title=title)


def _web_download(owner, recording):
    response = client_for(owner).get(f'/audio/{recording.id}?download=true')
    assert response.status_code == 200
    return response.headers['Content-Disposition']


def _api_download(owner, recording):
    plain_token, _ = api_token(owner, scopes='["read"]')
    response = anonymous_client().get(f'/api/v1/recordings/{recording.id}/audio?download=true',
                                      headers=bearer(plain_token))
    assert response.status_code == 200
    return response.headers['Content-Disposition']


# --- the routes, local storage ---------------------------------------------

def test_flac_stored_as_mp3_downloads_as_mp3_from_the_web_route(owner, tmp_path):
    with app.app_context():
        recording = _stored(owner, tmp_path, 'besprechung.flac')
        header = _web_download(owner, recording)
    assert _params(header) == ('Besprechung.mp3', None)


def test_flac_stored_as_mp3_downloads_as_mp3_from_api_v1(owner, tmp_path):
    with app.app_context():
        recording = _stored(owner, tmp_path, 'besprechung.flac')
        header = _api_download(owner, recording)
    assert _params(header) == ('besprechung.mp3', None)


def test_webm_stored_as_mp3_downloads_as_mp3(owner, tmp_path):
    with app.app_context():
        recording = _stored(owner, tmp_path, 'meeting.webm', title='Meeting')
        assert _params(_api_download(owner, recording)) == ('meeting.mp3', None)
        assert _params(_web_download(owner, recording)) == ('Meeting.mp3', None)


@pytest.mark.parametrize('original', ['notiz.MP3', 'clip.mp3'])
def test_a_matching_name_is_unchanged(owner, tmp_path, original):
    with app.app_context():
        recording = _stored(owner, tmp_path, original, title='Notiz')
        assert _params(_api_download(owner, recording)) == (original, None)
        ext = os.path.splitext(original)[1]
        assert _params(_web_download(owner, recording)) == (f'Notiz{ext}', None)


def test_a_non_ascii_name_keeps_filename_star_with_the_stored_extension(owner, tmp_path):
    with app.app_context():
        recording = _stored(owner, tmp_path, 'Запись-стерео.flac')
        plain, star = _params(_api_download(owner, recording))
    assert star == 'Запись-стерео.mp3'
    assert plain == f'recording-{recording.id}.mp3'


# --- the routes, object storage ----------------------------------------------

class _FakeS3:
    def __init__(self):
        self.calls = []

    def presign_get_url(self, locator, **kwargs):
        self.calls.append(kwargs)
        return 'https://s3.example/x'


def _object_storage(monkeypatch):
    service = StorageService.__new__(StorageService)
    service.settings = SimpleNamespace(presign_ttl_seconds=60, presign_public_ttl_seconds=60)
    service.s3 = _FakeS3()
    service.local = None
    monkeypatch.setattr(api_v1_module, 'get_storage_service', lambda: service)
    monkeypatch.setattr(recordings_module, 'get_storage_service', lambda: service)
    return service.s3


def test_object_storage_gets_the_same_name(owner, monkeypatch):
    s3 = _object_storage(monkeypatch)
    with app.app_context():
        recording = make_recording(owner, original_filename='besprechung.flac',
                                   audio_path='s3://bucket/recordings/1/20260101_besprechung.mp3',
                                   mime_type='audio/mpeg', file_size=11, title='Besprechung')
        plain_token, _ = api_token(owner, scopes='["read"]')
        api = anonymous_client().get(f'/api/v1/recordings/{recording.id}/audio?download=true',
                                     headers=bearer(plain_token))
        web = client_for(owner).get(f'/audio/{recording.id}?download=true')
    assert api.status_code == 302 and web.status_code == 302
    assert _params(s3.calls[0]['response_content_disposition']) == ('besprechung.mp3', None)
    assert _params(s3.calls[1]['response_content_disposition']) == ('Besprechung.mp3', None)


def test_object_storage_non_ascii_fallback_has_the_stored_extension(owner, monkeypatch):
    s3 = _object_storage(monkeypatch)
    with app.app_context():
        recording = make_recording(owner, original_filename='会議.webm',
                                   audio_path='s3://bucket/recordings/2/20260101_会議.mp3',
                                   mime_type='audio/mpeg', file_size=11)
        plain_token, _ = api_token(owner, scopes='["read"]')
        anonymous_client().get(f'/api/v1/recordings/{recording.id}/audio?download=true',
                               headers=bearer(plain_token))
    plain, star = _params(s3.calls[0]['response_content_disposition'])
    assert star == '会議.mp3'
    assert plain == f'recording-{recording.id}.mp3'


# --- the helper ----------------------------------------------------------------

@pytest.mark.parametrize('mime,locator,original,expected', [
    # a mismatch takes the stored type's extension
    ('audio/mpeg', 'x/1_besprechung.mp3', 'besprechung.flac', '.mp3'),
    ('audio/mpeg', 'x/1_meeting.mp3', 'meeting.webm', '.mp3'),
    # a match is kept as written
    ('audio/mpeg', 'x/1_notiz.mp3', 'notiz.MP3', '.MP3'),
    ('audio/flac', 'x/1_a.flac', 'a.flac', '.flac'),
    ('audio/aac', 'x/1_a.aac', 'a.aac', '.aac'),
    ('audio/ogg', 'x/1_a.ogg', 'a.ogg', '.ogg'),
    ('audio/ogg', 'x/1_a.opus', 'a.opus', '.opus'),
    ('audio/opus', 'x/1_a.opus', 'a.opus', '.opus'),
    ('audio/x-wav', 'x/1_a.wav', 'a.WAV', '.WAV'),
    ('audio/wav', 'x/1_a.wav', 'a.wav', '.wav'),
    # MP4 audio accepts .mp4 and .m4a
    ('audio/mp4', 'x/1_talk.m4a', 'talk.mp4', '.mp4'),
    ('audio/x-m4a', 'x/1_talk.m4a', 'talk.m4a', '.m4a'),
    ('audio/mp4', 'x/1_talk.m4a', 'talk.flac', '.m4a'),
    # retained video keeps its container's extension
    ('video/mp4', 'x/1_v.mp4', 'v.mp4', '.mp4'),
    ('video/mp4', 'x/1_v.mov', 'v.mov', '.mov'),
    ('video/webm', 'x/1_v.webm', 'v.webm', '.webm'),
    ('audio/webm', 'x/1_v.webm', 'v.mp4', '.webm'),
    ('audio/webm;codecs=opus', 'x/1_v.webm', 'v.wav', '.webm'),
    # the storage key settles an extension the type accepts
    ('audio/ogg', 'x/1_a.oga', 'a.flac', '.oga'),
    # a locator without an extension gives the type's first
    ('audio/flac', 'x/noext', 'a.mp3', '.flac'),
    # an unknown type takes the key's media extension, then .mp3
    (None, 'x/1_a.wav', 'a.flac', '.wav'),
    ('application/octet-stream', 'x/1_a.amr', 'a.flac', '.amr'),
    (None, 'x/noext', 'a.flac', '.mp3'),
    ('application/octet-stream', 'x/1_a.html', 'a.html', '.mp3'),
])
def test_download_extension(mime, locator, original, expected):
    from src.utils.filenames import download_extension
    assert download_extension(mime, locator, original) == expected


@pytest.mark.parametrize('name,ext,expected', [
    ('besprechung.flac', '.mp3', 'besprechung.mp3'),
    ('notiz.MP3', '.MP3', 'notiz.MP3'),
    ('meeting', '.mp3', 'meeting.mp3'),
    ('Meeting 3.5 hours', '.mp3', 'Meeting 3.5 hours.mp3'),
])
def test_with_download_extension(name, ext, expected):
    from src.utils.filenames import with_download_extension
    assert with_download_extension(name, ext) == expected


# --- the upload dialog note --------------------------------------------------

def test_upload_dialog_note_is_in_every_catalog():
    with open(os.path.join(ROOT, 'templates/components/upload-view.html'), encoding='utf-8') as f:
        assert "t('upload.conversionWarning')" in f.read()
    folder = os.path.join(ROOT, 'static/locales')
    texts = {}
    for name in sorted(os.listdir(folder)):
        with open(os.path.join(folder, name), encoding='utf-8') as f:
            texts[name] = json.load(f)['upload'].get('conversionWarning')
    assert all(texts.values()), texts
    assert len(set(texts.values())) == len(texts)
