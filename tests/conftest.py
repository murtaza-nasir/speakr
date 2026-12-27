"""Fixtures shared by the whole test tree.

The root ``conftest.py`` keeps the session database and the autouse
fixtures. This file holds fixtures that individual test modules used to
redeclare, so a module only defines its own when it needs different data.
"""

import pytest


@pytest.fixture
def disable_csrf():
    """Turn off CSRF verification for the test module that requests it."""
    from src.app import app

    previous = app.config.get("WTF_CSRF_ENABLED")
    app.config["WTF_CSRF_ENABLED"] = False
    yield
    app.config["WTF_CSRF_ENABLED"] = previous


@pytest.fixture
def world():
    from tests.request_body_support import make_world

    with make_world() as ids:
        yield ids


@pytest.fixture(scope="module")
def people():
    from tests.sharing_support import make_people

    with make_people() as ids:
        yield ids


@pytest.fixture
def rec(people):
    from tests.sharing_support import make_recording

    with make_recording(people) as ids:
        yield ids


@pytest.fixture
def ctx():
    from src.app import app

    with app.app_context():
        yield


@pytest.fixture
def folders_on():
    """Folders turned on for one test, and the previous value restored after it.

    The setting is off on a new database. A test that needs folders asks for
    this fixture, so its result does not depend on the tests that ran before.
    """
    from src.app import app
    from src.models import SystemSetting

    with app.app_context():
        previous = SystemSetting.get_setting("enable_folders", False)
        SystemSetting.set_setting("enable_folders", "true", setting_type="boolean")
    yield
    with app.app_context():
        SystemSetting.set_setting("enable_folders", "true" if previous else "false", setting_type="boolean")
