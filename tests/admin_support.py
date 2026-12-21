"""Fixtures and helpers for admin API tests.

Moved verbatim out of tests/test_cov_admin.py so importing tests no longer
depend on that test module. The app.config lines mirror the source module:
tests that imported the helpers from there got them set at import time.
"""
import uuid

import pytest

from src.app import app, db
from src.models import User

from tests.support import login as _login

app.config['WTF_CSRF_ENABLED'] = False
app.config['TESTING'] = True
def _mk_user(is_admin=False):
    """Create a uniquely-named user. Returns the persisted User."""
    suffix = uuid.uuid4().hex[:8]
    u = User(
        username=f"u_{suffix}",
        email=f"{suffix}@local.test",
        password="x",  # not used; login is via session injection
        is_admin=is_admin,
    )
    db.session.add(u)
    db.session.commit()
    return u


@pytest.fixture
def admin_user(ctx):
    u = _mk_user(is_admin=True)
    yield u
    db.session.delete(u)
    db.session.commit()


@pytest.fixture
def normal_user(ctx):
    u = _mk_user(is_admin=False)
    yield u
    db.session.delete(u)
    db.session.commit()


@pytest.fixture
def admin_client(admin_user):
    c = app.test_client()
    _login(c, admin_user)
    return c
