"""File hashing utility for duplicate detection."""

import hashlib

# 1 MiB reads (#711): small reads are slow on Docker Desktop bind mounts and
# SMB/NFS shares, where every read crosses the virtualisation or network layer.
HASH_CHUNK_BYTES = 1024 * 1024


def compute_file_sha256(filepath, chunk_size=HASH_CHUNK_BYTES):
    """
    Compute SHA-256 hash of a file, reading in chunks to handle large files.

    Args:
        filepath: Path to the file to hash
        chunk_size: Size of chunks to read at a time (default 1 MiB)

    Returns:
        64-character hex digest string
    """
    sha256 = hashlib.sha256()
    with open(filepath, 'rb') as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            sha256.update(chunk)
    return sha256.hexdigest()
