"""Every module that reads hot settings as attributes registers them with
system_settings.module_attributes, and each name resolves on every read.

A module names the settings it reads by their .env variable::

    _self, __getattr__ = module_attributes(__name__, 'ENABLE_INTERNAL_SHARING')

``_self.NAME`` then reads System Settings inside an app context and the
``.env`` value otherwise, with no value cached in the module. The key, the
variable and the default come from src/utils/system_settings.py.
"""

import importlib
import os
import sys
from pathlib import Path

import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.models import SystemSetting
from src.utils import system_settings
from src.utils.system_settings import module_attributes


def _modules_with_attributes():
    names = []
    for path in sorted((ROOT / "src").rglob("*.py")):
        if path.name == "system_settings.py":
            continue
        if "= module_attributes(" in path.read_text(encoding="utf-8"):
            names.append(".".join(path.relative_to(ROOT).with_suffix("").parts))
    return names


MODULES = _modules_with_attributes()


def _env_value_unlike(default):
    """An .env string whose parsed value differs from the default."""
    if isinstance(default, bool):
        return "false" if default else "true"
    if isinstance(default, int):
        return str(default + 7)
    return "hot-setting-test-value"


def _names(module):
    return dict(module.__getattr__.hot_names)


def test_the_modules_are_found():
    assert len(MODULES) >= 20
    assert "src.app" in MODULES and "src.tasks.processing" in MODULES


@pytest.mark.parametrize("module_name", MODULES)
def test_the_module_registers_through_the_owner(module_name):
    module = importlib.import_module(module_name)
    assert module._self is module
    assert module.__getattr__.__qualname__ == "module_attributes.<locals>.__getattr__"
    for name, key in _names(module).items():
        assert system_settings.setting(key).env == name


@pytest.mark.parametrize("module_name", MODULES)
def test_each_name_resolves_from_env_on_every_read(module_name, monkeypatch):
    module = importlib.import_module(module_name)
    for name, key in _names(module).items():
        s = system_settings.setting(key)
        # A real module attribute of the same name would hide the setting.
        assert name not in vars(module), name
        if s.choices:
            continue  # an unlisted value is not a value; covered by the owner tests

        monkeypatch.delenv(s.env, raising=False)
        assert getattr(module._self, name) == s.default, name

        monkeypatch.setenv(s.env, _env_value_unlike(s.default))
        expected = system_settings.env_value(key)
        assert expected != s.default, name
        assert getattr(module._self, name) == expected, name

    with pytest.raises(AttributeError):
        module.__getattr__("NOT_A_HOT_SETTING")


@pytest.mark.parametrize("module_name", MODULES)
def test_each_name_reads_system_settings_in_an_app_context(module_name, monkeypatch):
    module = importlib.import_module(module_name)
    calls = []

    def fake_get_setting(key, default_value=None):
        calls.append(key)
        s = system_settings.setting(key)
        return {"boolean": "true", "integer": "41", "float": "4.5"}.get(s.type, s.choices[0] if s.choices else "saved")

    monkeypatch.setattr(SystemSetting, "get_setting", staticmethod(fake_get_setting))
    names = _names(module)
    assert names
    with Flask("hot-settings-test").app_context():
        for name, key in names.items():
            monkeypatch.delenv(system_settings.setting(key).env, raising=False)
            value = getattr(module._self, name)
            assert calls[-1] == key, name
            assert value == system_settings.parse_saved(system_settings.setting(key), fake_get_setting(key)), name


def test_an_unknown_name_is_refused_at_registration():
    with pytest.raises(KeyError):
        module_attributes(__name__, "NOT_A_HOT_SETTING")


def test_the_helper_returns_the_module_and_a_getattr(monkeypatch):
    module, getattr_fn = module_attributes(__name__, "ENABLE_PUBLIC_SHARING")
    assert module is sys.modules[__name__]
    monkeypatch.delenv("ENABLE_PUBLIC_SHARING", raising=False)
    assert getattr_fn("ENABLE_PUBLIC_SHARING") is True
    monkeypatch.setenv("ENABLE_PUBLIC_SHARING", "false")
    assert getattr_fn("ENABLE_PUBLIC_SHARING") is False
