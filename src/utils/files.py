"""Small file-system helpers shared by services."""

import os


def safe_unlink(path):
    """Remove ``path`` when it exists, ignoring a missing file or OS error."""
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass
