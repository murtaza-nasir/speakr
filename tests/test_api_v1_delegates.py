"""Routes of the v1 API that call a view of another module.

The import is inside the route, so a wrong name is found only when the route is
called: POST /api/v1/speakers/merge answered 500 for every request.
"""
import ast
import importlib
import json
import pathlib
import secrets

import pytest

from src.app import app, db
from src.models import APIToken, Speaker, User
from src.utils.token_auth import hash_token

FILES = sorted(pathlib.Path("src/api").glob("*.py"))


def _local_imports():
    for path in FILES:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and (node.module or "").startswith("src"):
                for alias in node.names:
                    yield path.name, node.module, alias.name


def test_every_name_imported_from_the_application_exists():
    found, missing = 0, []
    for file, module, name in _local_imports():
        found += 1
        if not hasattr(importlib.import_module(module), name):
            try:
                importlib.import_module(f"{module}.{name}")
            except ImportError:
                missing.append(f"{file}: from {module} import {name}")
    assert found > 500
    assert missing == []


@pytest.fixture()
def two_speakers():
    with app.app_context():
        name = "d" + secrets.token_hex(5)
        user = User(username=name, email=f"{name}@example.com", password="x")
        other = User(username=name + "o", email=f"{name}o@example.com", password="x")
        db.session.add_all([user, other])
        db.session.commit()
        speakers = [Speaker(name="Keep", user_id=user.id), Speaker(name="Old", user_id=user.id),
                    Speaker(name="Theirs", user_id=other.id)]
        db.session.add_all(speakers)
        tokens = {}
        for scope in ("write", "read", "write delete"):
            tokens[scope] = "tok-" + secrets.token_urlsafe(16)
            db.session.add(APIToken(user_id=user.id, token_hash=hash_token(tokens[scope]), name="t",
                                    scopes=json.dumps(scope.split())))
        db.session.commit()
        ids = [s.id for s in speakers]
    return ids, tokens


def _merge(token, body):
    return app.test_client().post("/api/v1/speakers/merge", json=body,
                                  headers={"Authorization": f"Bearer {token}"})


def _exists(speaker_id):
    with app.app_context():
        return db.session.get(Speaker, speaker_id) is not None


def test_speakers_are_merged(two_speakers):
    (keep, old, _), tokens = two_speakers
    preview = _merge(tokens["write delete"], {"target_id": keep, "source_ids": [old], "preview": True})
    assert preview.status_code == 200 and _exists(old)
    resp = _merge(tokens["write delete"], {"target_id": keep, "source_ids": [old]})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json()["speaker"]["id"] == keep
    assert _exists(keep) and not _exists(old)


def test_the_merge_needs_both_scopes_and_own_speakers(two_speakers):
    (keep, old, theirs), tokens = two_speakers
    for scopes in ("read", "write"):
        assert _merge(tokens[scopes], {"target_id": keep, "source_ids": [old]}).status_code == 403
    assert _merge(tokens["write delete"], {"target_id": keep, "source_ids": [theirs]}).status_code == 400
    assert _exists(old) and _exists(theirs)
