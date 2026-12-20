"""The Docker migration helper invokes the migration script at its real path.

The migration script lives under scripts/, while the image runs from /app
(PYTHONPATH=/app), so the path passed to python must be
scripts/migrate_existing_recordings.py both in the helper and in the startup log
that points operators at it.
"""

import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_migrate_docker_invokes_existing_script():
    source = open(os.path.join(ROOT, "scripts", "migrate_docker.sh"), encoding="utf-8").read()
    paths = re.findall(r"python\s+([^\s'\"-]+\.py)\b", source)
    assert paths
    assert paths == ["scripts/migrate_existing_recordings.py"] * len(paths)
    for path in paths:
        assert os.path.isfile(os.path.join(ROOT, path)), path


def test_startup_log_names_the_script_path():
    source = open(os.path.join(ROOT, "src", "init_db.py"), encoding="utf-8").read()
    assert "python scripts/migrate_existing_recordings.py" in source
    assert "'python migrate_existing_recordings.py'" not in source
