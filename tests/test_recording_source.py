import hashlib
import os
import tempfile
import unittest
from unittest.mock import MagicMock
from io import BytesIO
from werkzeug.datastructures import FileStorage

from src.services.recording_source import (
    FileStorageSource,
    PathSource,
    coerce_source,
)


class TestFileStorageSource(unittest.TestCase):
    def test_delegates(self):
        fs = FileStorage(stream=BytesIO(b'hello'), filename='a.mp3')
        src = FileStorageSource(fs)
        self.assertEqual(src.filename, 'a.mp3')
        self.assertEqual(src.tell(), 0)
        fs.seek(0, 2)
        self.assertEqual(src.tell(), 5)
        src.seek(0)
        dst = tempfile.mktemp()
        src.save(dst)
        with open(dst, 'rb') as f:
            self.assertEqual(f.read(), b'hello')
        os.remove(dst)


class TestSaveAndHash(unittest.TestCase):
    def test_filestorage_save_and_hash_stages_and_hashes_in_one_pass(self):
        payload = b'hello world' * 100
        fs = FileStorage(stream=BytesIO(payload), filename='a.mp3')
        src = FileStorageSource(fs)
        dst = tempfile.mktemp()
        try:
            digest = src.save_and_hash(dst)
            self.assertEqual(digest, hashlib.sha256(payload).hexdigest())
            with open(dst, 'rb') as f:
                self.assertEqual(f.read(), payload)
            self.assertEqual(fs.stream.tell(), len(payload))
        finally:
            if os.path.exists(dst):
                os.remove(dst)

    def test_filestorage_save_and_hash_falls_back_for_a_wrapped_source(self):
        class Wrapped:
            filename = 'x.wav'

            def __init__(self):
                self.saved = []

            def save(self, destination, **kwargs):
                self.saved.append((destination, kwargs))
                with open(destination, 'wb') as f:
                    f.write(b'wrapped-bytes')

        wrapped = Wrapped()
        src = FileStorageSource(wrapped)
        dst = tempfile.mktemp()
        try:
            digest = src.save_and_hash(dst)
            self.assertEqual(digest, hashlib.sha256(b'wrapped-bytes').hexdigest())
            self.assertEqual(wrapped.saved[0][0], dst)
            with open(dst, 'rb') as f:
                self.assertEqual(f.read(), b'wrapped-bytes')
        finally:
            if os.path.exists(dst):
                os.remove(dst)

    def test_filestorage_save_and_hash_falls_back_for_a_filestorage_subclass(self):
        # A subclass with its own save() (ReassembledUpload moves the joined
        # file to the destination path) must keep that contract: staging goes
        # through save() with the path and the staged copy is hashed.
        import shutil

        class Moving(FileStorage):
            def __init__(self, path):
                super().__init__(stream=open(path, 'rb'), filename='moved.wav')
                self._path = path

            def save(self, dst, buffer_size=None):
                self.close()
                shutil.move(self._path, dst)

        payload = b'moved-bytes' * 100
        fd, path = tempfile.mkstemp()
        os.write(fd, payload)
        os.close(fd)
        src = FileStorageSource(Moving(path))
        dst = tempfile.mktemp()
        try:
            digest = src.save_and_hash(dst)
            self.assertEqual(digest, hashlib.sha256(payload).hexdigest())
            with open(dst, 'rb') as f:
                self.assertEqual(f.read(), payload)
            self.assertFalse(os.path.exists(path))
        finally:
            if os.path.exists(path):
                os.remove(path)
            if os.path.exists(dst):
                os.remove(dst)
    def test_path_source_save_and_hash_copies_and_hashes(self):
        payload = b'path-bytes' * 1000
        fd, path = tempfile.mkstemp()
        os.write(fd, payload)
        os.close(fd)
        dst = tempfile.mktemp()
        try:
            src = PathSource(path)
            digest = src.save_and_hash(dst)
            self.assertEqual(digest, hashlib.sha256(payload).hexdigest())
            with open(dst, 'rb') as f:
                self.assertEqual(f.read(), payload)
            src.close()
        finally:
            os.remove(path)
            if os.path.exists(dst):
                os.remove(dst)


class TestPathSource(unittest.TestCase):
    def test_delegates(self):
        fd, path = tempfile.mkstemp()
        os.write(fd, b'world')
        os.close(fd)
        try:
            src = PathSource(path)
            self.assertEqual(src.filename, os.path.basename(path))
            src.seek(0, 2)
            self.assertEqual(src.tell(), 5)
            src.seek(0)
            dst = tempfile.mktemp()
            src.save(dst)
            with open(dst, 'rb') as f:
                self.assertEqual(f.read(), b'world')
            os.remove(dst)
            src.close()
        finally:
            os.remove(path)


class TestCoerceSource(unittest.TestCase):
    def test_none(self):
        self.assertIsNone(coerce_source())

    def test_filestorage_wrapped(self):
        fs = FileStorage(stream=BytesIO(b'x'), filename='x.mp3')
        src = coerce_source(uploaded_file=fs)
        self.assertIsInstance(src, FileStorageSource)

    def test_path_source_passthrough(self):
        fd, path = tempfile.mkstemp()
        os.close(fd)
        try:
            ps = PathSource(path)
            self.assertIs(coerce_source(source=ps), ps)
        finally:
            os.remove(path)

    def test_source_wins_over_uploaded(self):
        fs = FileStorage(stream=BytesIO(b'x'), filename='x.mp3')
        fd, path = tempfile.mkstemp()
        os.close(fd)
        try:
            ps = PathSource(path)
            self.assertIs(coerce_source(uploaded_file=fs, source=ps), ps)
        finally:
            os.remove(path)

    def test_raw_filestorage_as_source_wrapped(self):
        """A raw FileStorage passed as ``source`` is wrapped like the other
        input form, so every caller sees the same adapter."""
        fs = FileStorage(stream=BytesIO(b'x'), filename='x.mp3')
        self.assertIsInstance(coerce_source(source=fs), FileStorageSource)

    def test_unsupported_source_rejected(self):
        with self.assertRaises(TypeError):
            coerce_source(source=object())
        with self.assertRaises(TypeError):
            coerce_source(uploaded_file=object())


if __name__ == '__main__':
    unittest.main()
