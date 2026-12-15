"""Source adapters for Speakr's recording ingestion pipeline.

Speakr ingests recordings from more than one origin: an HTTP upload (a
Werkzeug ``FileStorage``) and a file dropped into the auto-process watch
directory (a path on disk).  Both feed the same :func:`ingest_uploaded_recording`
pipeline, but that function historically spoke only ``FileStorage``: it called
``.filename``, ``.seek``, ``.tell`` and ``.save`` on its input.

This module introduces the seam the ingestion pipeline actually needs: a
small :class:`RecordingSource` protocol that describes "something we can read
bytes from and copy to a staging path", plus one adapter per origin.  Two real
adapters justify the seam; a single one would be a speculative abstraction.

Adapters
--------
* :class:`FileStorageSource` - wraps a Werkzeug ``FileStorage`` (HTTP upload).
* :class:`PathSource` - wraps a path on disk (auto-process monitor).

Both stage the bytes and compute their SHA-256 in one pass
(:meth:`RecordingSource.save_and_hash`).

The protocol is structural, so callers may pass either an adapter or a raw
``FileStorage``; :func:`coerce_source` normalises the latter.
"""

import hashlib
import os
import shutil
from typing import Protocol

from werkzeug.datastructures import FileStorage

# Werkzeug copies an upload in 16 KiB pieces by default. 1 MiB pieces (#711)
# stage a large upload several times faster on Docker Desktop bind mounts and
# SMB/NFS shares, where each write crosses the virtualisation or network layer.
UPLOAD_BUFFER_BYTES = 1024 * 1024


class RecordingSource(Protocol):
    """The minimal read/copy contract the ingestion pipeline relies on."""

    @property
    def filename(self) -> str:
        """Original filename of the source (used for MIME/extension hints)."""

    def seek(self, offset: int, whence: int = 0) -> int:
        ...

    def tell(self) -> int:
        ...

    def save(self, destination: str) -> None:
        """Copy the full source bytes into ``destination`` (a filesystem path)."""

    def save_and_hash(self, destination: str) -> str:
        """Copy the full source bytes into ``destination`` and return their SHA-256.

        Hashing while the bytes are staged avoids reading the whole upload a
        second time before it is probed.
        """


class _HashingWriter:
    """File-like wrapper that updates a SHA-256 digest as bytes are written."""

    def __init__(self, target, digest):
        self._target = target
        self._digest = digest

    def write(self, data):
        self._digest.update(data)
        return self._target.write(data)

    def flush(self):
        return self._target.flush()


class FileStorageSource:
    """Adapter around a Werkzeug ``FileStorage`` (the HTTP upload case)."""

    def __init__(self, file_storage):
        self._file = file_storage

    @property
    def filename(self) -> str:
        return getattr(self._file, 'filename', '') or ''

    def seek(self, offset, whence=0):
        return self._file.seek(offset, whence)

    def tell(self):
        return self._file.tell()

    def save(self, destination):
        self._file.save(destination, buffer_size=UPLOAD_BUFFER_BYTES)

    def save_and_hash(self, destination):
        # Exactly FileStorage: a subclass may override save() with its own
        # contract (ReassembledUpload moves the joined file to the given
        # path), which a hashing writer would break.
        if type(self._file) is FileStorage:
            digest = hashlib.sha256()
            with open(destination, 'wb') as target:
                self._file.save(_HashingWriter(target, digest), buffer_size=UPLOAD_BUFFER_BYTES)
            return digest.hexdigest()
        # A duck-typed wrapped source, or a FileStorage subclass with its
        # own save(), may only accept a path, so stage it and hash the
        # staged copy.
        self.save(destination)
        from src.utils.file_hash import compute_file_sha256
        return compute_file_sha256(destination)


class PathSource:
    """Adapter around a path on disk (the auto-process monitor case)."""

    def __init__(self, path):
        self._path = str(path)
        self._handle = None

    @property
    def filename(self) -> str:
        return os.path.basename(self._path)

    def _open(self):
        if self._handle is None or self._handle.closed:
            self._handle = open(self._path, 'rb')
        return self._handle

    def seek(self, offset, whence=0):
        return self._open().seek(offset, whence)

    def tell(self):
        return self._open().tell()

    def save(self, destination):
        # Copy the whole file; the ingestion pipeline then owns the staging copy.
        shutil.copyfile(self._path, destination)

    def save_and_hash(self, destination):
        from src.utils.file_hash import HASH_CHUNK_BYTES

        digest = hashlib.sha256()
        with open(self._path, 'rb') as source, open(destination, 'wb') as target:
            while True:
                chunk = source.read(HASH_CHUNK_BYTES)
                if not chunk:
                    break
                digest.update(chunk)
                target.write(chunk)
        return digest.hexdigest()

    def close(self):
        if self._handle is not None and not self._handle.closed:
            self._handle.close()
            self._handle = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


_SOURCE_ATTRS = ('filename', 'seek', 'tell', 'save')


def _has_source_contract(candidate):
    return all(hasattr(candidate, attr) for attr in _SOURCE_ATTRS)


def coerce_source(uploaded_file=None, source=None):
    """Return a :class:`RecordingSource` for either input form.

    ``source`` (an adapter) wins when given; otherwise a raw ``FileStorage``
    is wrapped in :class:`FileStorageSource`.  Returns ``None`` if neither is
    provided, so callers can keep their existing "no file" handling.

    The check is deliberately explicit rather than
    ``isinstance(obj, RecordingSource)``: runtime-checkable Protocols treat
    data members inconsistently across Python versions, and a raw
    ``FileStorage`` must always be wrapped so the seam stays uniform.
    """
    candidate = source if source is not None else uploaded_file
    if candidate is None:
        return None
    if isinstance(candidate, (FileStorageSource, PathSource)):
        return candidate
    if _has_source_contract(candidate):
        # A raw FileStorage (or any duck-typed source) is wrapped so every
        # caller sees the same adapter, on every supported Python version.
        return FileStorageSource(candidate)
    kind = 'source' if source is not None else 'uploaded_file'
    raise TypeError(f'unsupported {kind} type: {type(candidate)!r}')
