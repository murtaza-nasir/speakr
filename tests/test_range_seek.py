"""A byte range is served by seeking to its start (#710).

Under gunicorn, werkzeug serves a range through gunicorn's FileWrapper. That
class has no seekable(), so every byte before the range start was read and
discarded: the first byte of a range near the end of a 1.7 GB video came after
a read of the whole file. SeekableFileWrapperMiddleware gives the server's
wrapper class seek support. These tests use gunicorn's own FileWrapper and
count the bytes read from the file.
"""

import io
import os
import struct
import uuid
import wave

import pytest
from werkzeug.wsgi import _RangeWrapper

from gunicorn.http.wsgi import FileWrapper as GunicornFileWrapper

from src.utils.file_wrapper import SeekableFileWrapperMiddleware, seekable_wrapper_class
from tests.audit_log_support import (  # noqa: E402
    anonymous_client, app, audit, client_for, db, make_recording, make_user,
    remove_users, reset_audit_settings, set_setting,
)
from src.models import Share, SystemSetting  # noqa: E402

app.config['WTF_CSRF_ENABLED'] = False
app.config['TESTING'] = True

SIZE_FRAMES = 400_000  # 800 kB of 16-bit mono samples


class CountingWrapper(GunicornFileWrapper):
    """gunicorn's FileWrapper, counting the bytes it reads from the file."""

    bytes_read = 0

    def __next__(self):
        data = super().__next__()
        CountingWrapper.bytes_read += len(data)
        return data


@pytest.fixture(autouse=True)
def created():
    with app.app_context():
        reset_audit_settings()
        audit.flush()
        audit.reset_memory()
        users = []
        CountingWrapper.bytes_read = 0
        yield users
        audit.flush()
        db.session.rollback()
        SystemSetting.set_setting('enable_public_sharing', None, None, 'boolean')
        remove_users(users)


def _recording(created, tmp_path):
    owner = make_user(created)
    path = tmp_path / f'{uuid.uuid4().hex}.wav'
    with wave.open(str(path), 'wb') as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b''.join(struct.pack('<h', i % 3000) for i in range(SIZE_FRAMES)))
    size = os.path.getsize(path)
    recording = make_recording(owner, audio_path=str(path), mime_type='audio/wav', file_size=size)
    return owner, recording, str(path), size


def _gunicorn_environ():
    return {'wsgi.file_wrapper': CountingWrapper}


def _assert_tail_range(resp, path, start, size):
    assert resp.status_code == 206, resp.status_code
    assert resp.headers['Content-Range'] == f'bytes {start}-{size - 1}/{size}'
    with open(path, 'rb') as f:
        f.seek(start)
        assert resp.get_data() == f.read()
    # Only the range itself is read, plus at most one block.
    assert CountingWrapper.bytes_read <= (size - start) + 8192, CountingWrapper.bytes_read


def test_the_seekable_class_passes_the_server_type_check():
    cls = seekable_wrapper_class(GunicornFileWrapper)
    assert issubclass(cls, GunicornFileWrapper)
    assert seekable_wrapper_class(GunicornFileWrapper) is cls
    with open(__file__, 'rb') as f:
        wrapper = cls(f)
        assert isinstance(wrapper, GunicornFileWrapper)
        assert wrapper.seekable()
        wrapper.seek(10)
        assert wrapper.tell() == 10


def test_a_stream_that_cannot_seek_is_read_through():
    class Pipe(io.RawIOBase):
        def readable(self):
            return True

        def seekable(self):
            return False

        def readinto(self, b):
            b[:4] = b'abcd'
            return 4

    assert not seekable_wrapper_class(GunicornFileWrapper)(Pipe()).seekable()


def test_the_middleware_replaces_only_a_wrapper_without_seek():
    seen = {}

    def inner(environ, start_response):
        seen['wrapper'] = environ.get('wsgi.file_wrapper')
        return []

    mw = SeekableFileWrapperMiddleware(inner)
    mw({'wsgi.file_wrapper': GunicornFileWrapper}, None)
    assert seen['wrapper'] is seekable_wrapper_class(GunicornFileWrapper)
    from werkzeug.wsgi import FileWrapper as WerkzeugFileWrapper
    mw({'wsgi.file_wrapper': WerkzeugFileWrapper}, None)
    assert seen['wrapper'] is WerkzeugFileWrapper
    mw({}, None)
    assert seen['wrapper'] is None


def test_gunicorn_wrapper_alone_reads_up_to_the_range_start(tmp_path):
    """The cause of #710: without seek support the range start is read through."""
    path = tmp_path / 'f.bin'
    path.write_bytes(os.urandom(200_000))
    with open(path, 'rb') as f:
        wrapper = CountingWrapper(f)
        body = b''.join(_RangeWrapper(wrapper, 190_000, 10_000))
    assert len(body) == 10_000
    assert CountingWrapper.bytes_read >= 190_000


def test_audio_route_range_near_the_end_is_not_read_through(created, tmp_path):
    owner, recording, path, size = _recording(created, tmp_path)
    start = size - 1000
    resp = client_for(owner).get(f'/audio/{recording.id}', headers={'Range': f'bytes={start}-'},
                                 environ_base=_gunicorn_environ())
    _assert_tail_range(resp, path, start, size)


def test_audio_route_range_in_the_middle_is_exact(created, tmp_path):
    owner, recording, path, size = _recording(created, tmp_path)
    start, end = size // 2, size // 2 + 4999
    resp = client_for(owner).get(f'/audio/{recording.id}', headers={'Range': f'bytes={start}-{end}'},
                                 environ_base=_gunicorn_environ())
    assert resp.status_code == 206
    with open(path, 'rb') as f:
        f.seek(start)
        assert resp.get_data() == f.read(5000)
    assert CountingWrapper.bytes_read <= 5000 + 8192


def test_full_response_and_416_are_unchanged(created, tmp_path):
    owner, recording, path, size = _recording(created, tmp_path)
    client = client_for(owner)
    resp = client.get(f'/audio/{recording.id}', environ_base=_gunicorn_environ())
    assert resp.status_code == 200
    with open(path, 'rb') as f:
        assert resp.get_data() == f.read()
    resp = client.get(f'/audio/{recording.id}', headers={'Range': f'bytes={size}-{size}'},
                      environ_base=_gunicorn_environ())
    assert resp.status_code == 416
    assert resp.headers.get('Content-Range') == f'bytes */{size}'


def test_share_route_range_near_the_end_is_not_read_through(created, tmp_path):
    owner, recording, path, size = _recording(created, tmp_path)
    set_setting('enable_public_sharing', 'true')
    share = Share(recording_id=recording.id, user_id=owner.id)
    db.session.add(share)
    db.session.commit()
    start = size - 1000
    resp = anonymous_client().get(f'/share/audio/{share.public_id}', headers={'Range': f'bytes={start}-'},
                                  environ_base=_gunicorn_environ())
    _assert_tail_range(resp, path, start, size)


def test_the_app_is_wrapped_by_the_middleware():
    from src.app import app
    assert isinstance(app.wsgi_app.app, SeekableFileWrapperMiddleware)
