"""Folder-settings context managers for the folder tests.

Moved verbatim out of tests/test_folder_settings_off.py so importing tests
no longer depend on that test module. This is the context manager, not the
``folders_on`` fixture in tests/conftest.py.
"""
from contextlib import contextmanager

from src.models import SystemSetting
@contextmanager
def folders_on():
    """enable_folders on for the block, as an admin sets it; restored afterwards."""
    previous = SystemSetting.get_setting("enable_folders", False)
    SystemSetting.set_setting("enable_folders", "true", setting_type="boolean")
    try:
        yield
    finally:
        SystemSetting.set_setting("enable_folders", "true" if previous else "false", setting_type="boolean")
