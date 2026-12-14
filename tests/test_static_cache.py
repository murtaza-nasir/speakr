"""Cache headers for versioned static assets."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import _app_version, app
from src.utils.static_cache import IMMUTABLE


def test_current_version_is_cached_for_a_year():
    response = app.test_client().get(f"/static/js/i18n.js?v={_app_version}")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == IMMUTABLE


def test_another_version_or_unversioned_asset_is_not_immutable():
    client = app.test_client()
    wrong = client.get("/static/js/i18n.js?v=not-this-release")
    plain = client.get("/static/js/i18n.js")
    assert wrong.headers["Cache-Control"] != IMMUTABLE
    assert plain.headers["Cache-Control"] != IMMUTABLE
    assert "no-store" not in plain.headers.get("Cache-Control", "")
    assert "private" not in plain.headers.get("Cache-Control", "")


def test_debug_run_does_not_mark_versioned_assets_immutable(monkeypatch):
    monkeypatch.setattr(app, "debug", True)
    response = app.test_client().get(f"/static/js/i18n.js?v={_app_version}")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] != IMMUTABLE


def test_development_env_does_not_mark_versioned_assets_immutable(monkeypatch):
    monkeypatch.setenv("FLASK_ENV", "development")
    response = app.test_client().get(f"/static/js/i18n.js?v={_app_version}")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] != IMMUTABLE


def test_hashed_bundle_asset_keeps_the_immutable_header(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    asset = dist / "app-AAAA1111.js"
    asset.write_text("export {};", encoding="utf-8")
    old_static = app.static_folder
    try:
        app.static_folder = str(tmp_path)
        with app.test_request_context("/static/dist/app-AAAA1111.js"):
            from flask import Response
            from src.utils import js_bundle
            response = js_bundle.immutable_bundle_headers(Response(status=200))
        assert response.headers["Cache-Control"] == IMMUTABLE
    finally:
        app.static_folder = old_static
