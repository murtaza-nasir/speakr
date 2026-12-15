"""The per-user diarize preference is a leftover (#412 audit, item S2).

Its Account-page checkbox was removed in Aug 2025, but the save handler kept
writing the field from the missing checkbox (always False) and API v1 reported
it, while transcription never read it. Saves no longer touch it, and API v1
reports what transcription actually does: the active connector's default.
"""

import os
import sys
import uuid
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.api import api_v1
from src.models import User

app.config["WTF_CSRF_ENABLED"] = False


@pytest.mark.parametrize("form", [
    {"user_name": "Ana"},
    {"preferences_form": "1", "ui_language": "en"},
], ids=["account information", "preferences"])
def test_account_save_leaves_the_diarize_field_alone(form):
    with app.app_context():
        user = User(username=f"dia_{uuid.uuid4().hex[:10]}", email=f"dia_{uuid.uuid4().hex[:10]}@local.test",
                    password="x", diarize=True)
        db.session.add(user)
        db.session.commit()
        uid = user.id
    try:
        client = app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = str(uid)
            session["_fresh"] = True
        assert client.post("/account", data=form).status_code == 302
        with app.app_context():
            assert db.session.get(User, uid).diarize is True
    finally:
        with app.app_context():
            User.query.filter_by(id=uid).delete()
            db.session.commit()


def test_api_reports_the_connector_default():
    for supports, default, expected in [(True, True, True), (True, False, False), (False, True, False)]:
        connector = MagicMock(supports_diarization=supports, default_diarize=default)
        registry = MagicMock()
        registry.get_active_connector.return_value = connector
        with app.app_context(), patch("src.services.transcription.registry.get_registry", return_value=registry):
            assert api_v1._effective_diarize() is expected


def test_api_reports_false_when_no_connector_is_available():
    with app.app_context(), patch("src.services.transcription.registry.get_registry", side_effect=RuntimeError("none")):
        assert api_v1._effective_diarize() is False
