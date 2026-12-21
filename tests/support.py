"""Shared helpers for the test suite.

Fixtures used across the tree live in ``tests/conftest.py``. The plain
functions here are imported by name because pytest does not inject
non-fixture helpers into test modules.
"""

import shutil

import pytest
from flask import g, has_app_context
from flask.testing import FlaskClient


needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None,
    reason="ffmpeg is not installed",
)
needs_ffmpeg_ffprobe = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg and ffprobe are not installed",
)


class LoginClient(FlaskClient):
    """A test client whose every request loads its user afresh."""

    def open(self, *args, **kwargs):
        if has_app_context():
            g.pop("_login_user", None)
        return super().open(*args, **kwargs)


def login_client(app, user, *, client_class=None, client_kwargs=None,
                 fresh=True, clear=None):
    """Return a client signed in as ``user`` (a user object or an id)."""
    if client_class is not None:
        client = client_class(app, app.response_class, **(client_kwargs or {}))
    else:
        client = app.test_client()
    if clear == "pop" and has_app_context():
        g.pop("_login_user", None)
    with client.session_transaction() as sess:
        if clear == "session":
            sess.clear()
        sess["_user_id"] = str(getattr(user, "id", user))
        if fresh:
            sess["_fresh"] = True
    if clear == "attrs":
        for attr in ("_login_user", "_flask_login_user"):
            if hasattr(g, attr):
                delattr(g, attr)
    return client


def login(client, user):
    """Sign ``client`` in as ``user`` without clearing other session state."""
    with client.session_transaction() as sess:
        sess["_user_id"] = str(getattr(user, "id", user))
        sess["_fresh"] = True


def login_clearing(client, user):
    """Sign ``client`` in as ``user``, dropping the previous session user."""
    with client.session_transaction() as sess:
        sess.clear()
        sess["_user_id"] = str(getattr(user, "id", user))
        sess["_fresh"] = True
    try:
        g.pop("_login_user", None)
    except RuntimeError:
        pass


def make_user(prefix, **fields):
    """Create a committed user with a unique name and return it."""
    import uuid

    from src.database import db
    from src.models import User

    suffix = uuid.uuid4().hex[:8]
    fields.setdefault("username", f"{prefix}_{suffix}")
    fields.setdefault("email", f"{prefix}_{suffix}@local.test")
    fields.setdefault("password", "x")
    user = User(**fields)
    db.session.add(user)
    db.session.commit()
    return user
def reset_registry():
    """Reset the connector registry singleton."""
    from src.services.transcription import registry
    registry._registry = None
    registry.ConnectorRegistry._instance = None
    registry.ConnectorRegistry._initialized = False
    registry.ConnectorRegistry._active_connector = None
    registry.ConnectorRegistry._connector_name = ""
