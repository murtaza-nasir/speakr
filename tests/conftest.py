"""Fixtures shared by the whole test tree.

The root ``conftest.py`` keeps the session database and the autouse
fixtures. This file holds fixtures that individual test modules used to
redeclare, so a module only defines its own when it needs different data.
"""

import pytest


@pytest.fixture
def world():
    from tests.request_body_support import make_world

    with make_world() as ids:
        yield ids


@pytest.fixture
def ctx():
    from src.app import app

    with app.app_context():
        yield
