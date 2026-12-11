"""Regression tests for the open-redirect class in is_safe_url.

The original implementation validated ``urljoin(host_url, target)`` while
``redirect()`` was called with the raw ``target``. A scheme-relative input
such as ``////evil.com`` looked safe to the validator (urljoin resolves it
to a same-host path) but the browser, given the raw value in the Location
header, treats it as a network-path redirect to ``evil.com``.

The current validator only allows local relative paths, so the same raw
value flows through both the safety check and the redirect call.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.utils.security import is_safe_url


def test_rejects_scheme_relative_redirect():
    assert is_safe_url('//evil.com') is False
    assert is_safe_url('////evil.com') is False
    assert is_safe_url('//evil.com/path') is False


@pytest.mark.parametrize("target", [
    pytest.param('http://evil.com/login', id="absolute-http"),
    pytest.param('https://evil.com/login', id="absolute-https"),
    pytest.param('javascript:alert(1)', id="absolute-javascript"),
    pytest.param('data:text/html,<script>', id="absolute-data"),
    pytest.param(None, id="not-text-none"),
    pytest.param('', id="empty-string"),
    pytest.param(b'/path', id="not-text-bytes"),
    pytest.param(123, id="not-text-number"),
])
def test_rejects_absolute_url_empty_or_non_string(target):
    assert is_safe_url(target) is False


def test_rejects_backslash_variants():
    assert is_safe_url('/\\evil.com') is False
    assert is_safe_url('\\\\evil.com') is False
    assert is_safe_url('/path\\evil.com') is False


def test_rejects_relative_paths_without_leading_slash():
    assert is_safe_url('recordings/123') is False
    assert is_safe_url('account') is False


def test_rejects_control_characters():
    assert is_safe_url('/path\nLocation: http://evil.com') is False
    assert is_safe_url('/path\r\nX-Injected: 1') is False
    assert is_safe_url('/path\x00') is False


def test_accepts_local_paths():
    assert is_safe_url('/') is True
    assert is_safe_url('/recordings') is True
    assert is_safe_url('/recordings/123') is True
    assert is_safe_url('/account?tab=preferences') is True
    assert is_safe_url('/recordings#section') is True

