"""A failed download from S3 (src/services/storage/s3.py, materialize).

One test, of the behaviour that is expected and not there yet: the temporary
file the download was to fill is not left behind. The S3 client is a fake at
the client boundary that writes part of the object and then fails, as a
dropped connection or a missing object does.

The rest of the backend is covered by test_cov_storage_s3.py.
"""

import os
import tempfile

import pytest
from botocore.exceptions import ClientError

from src.services.storage.interfaces import StorageLocator
from src.services.storage.s3 import S3StorageBackend


class _FailingClient:
    def download_file(self, bucket, key, path):
        with open(path, "wb") as f:
            f.write(b"first part of the audio")
        raise ClientError({"Error": {"Code": "404", "Message": "Not Found"},
                           "ResponseMetadata": {"HTTPStatusCode": 404}}, "GetObject")


@pytest.mark.xfail(strict=True, reason="materialize creates the temporary file before the download and does not "
                                       "remove it when the download fails; the storage service only cleans up a "
                                       "file that materialize returned")
def test_a_failed_download_leaves_no_temporary_file(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    backend = S3StorageBackend(bucket="recordings")
    backend._client = _FailingClient()

    with pytest.raises(ClientError):
        backend.materialize(StorageLocator(scheme="s3", raw="s3://recordings/a/talk.mp3", bucket="recordings",
                                           key="a/talk.mp3"))

    assert os.listdir(tmp_path) == []
