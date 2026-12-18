"""Regression tests for /api/v1/users/me (issue #281).

Companion apps need a way to display the current user's identity without
scraping a private endpoint. This endpoint returns a stable subset of the
profile and preferences fields plus group memberships.
"""

import json
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import User
from src.models.organization import Group, GroupMembership

from tests.support import login as _login

app.config["WTF_CSRF_ENABLED"] = False


def _setup_user(username_prefix, **overrides):
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"{username_prefix[:11]}_{suffix}",
        email=f"{username_prefix}_{suffix}@local.test",
        password="x",
        **overrides,
    )
    db.session.add(user)
    db.session.commit()
    return user


def test_users_me_returns_authenticated_user():
    with app.app_context():
        user = _setup_user(
            "me_basic",
            name="Test User",
            is_admin=True,
            email_verified=True,
            ui_language="fr",
            extract_events=True,
        )
        client = app.test_client()
        _login(client, user)
        resp = client.get("/api/v1/users/me")
        assert resp.status_code == 200, resp.data
        body = resp.get_json()
        assert body["id"] == user.id
        assert body["username"] == user.username
        assert body["email"] == user.email
        assert body["name"] == "Test User"
        assert body["is_admin"] is True
        assert body["email_verified"] is True
        assert body["preferences"]["ui_language"] == "fr"
        assert body["preferences"]["extract_events"] is True
        # The recording page: stats shown, and stats and files at the bottom of their tab, until changed
        assert body["preferences"]["show_speaker_stats"] is True
        assert body["preferences"]["files_position"] == "below"
        assert body["preferences"]["stats_position"] == "below"
        user.show_speaker_stats = False
        user.files_position = "above"
        db.session.commit()
        prefs = client.get("/api/v1/users/me").get_json()["preferences"]
        assert prefs["show_speaker_stats"] is False and prefs["files_position"] == "above"
        # Each of the two places is its own choice
        assert prefs["stats_position"] == "below"
        user.stats_position = "above"
        user.files_position = None
        db.session.commit()
        prefs = client.get("/api/v1/users/me").get_json()["preferences"]
        assert prefs["stats_position"] == "above" and prefs["files_position"] == "below"
        assert body["group_memberships"] == []
        db.session.delete(user)
        db.session.commit()


def test_users_me_includes_group_memberships():
    with app.app_context():
        user = _setup_user("me_group")
        group = Group(name=f"group_{uuid.uuid4().hex[:8]}", description="t")
        db.session.add(group)
        db.session.flush()
        db.session.add(GroupMembership(group_id=group.id, user_id=user.id, role="admin"))
        db.session.commit()
        client = app.test_client()
        _login(client, user)
        resp = client.get("/api/v1/users/me")
        assert resp.status_code == 200
        body = resp.get_json()
        assert len(body["group_memberships"]) == 1
        membership = body["group_memberships"][0]
        assert membership["group_id"] == group.id
        assert membership["group_name"] == group.name
        assert membership["role"] == "admin"
        GroupMembership.query.filter_by(group_id=group.id, user_id=user.id).delete()
        db.session.expire_all()
        db.session.delete(db.session.get(Group, group.id))
        db.session.delete(db.session.get(User, user.id))
        db.session.commit()


def test_users_me_requires_auth():
    with app.app_context():
        client = app.test_client()
        resp = client.get("/api/v1/users/me", follow_redirects=False)
        # @login_required redirects to login page when unauthenticated
        assert resp.status_code in (302, 401), resp.status_code


def test_users_me_round_trips_ai_prompt_and_notes_preferences():
    with app.app_context():
        user = _setup_user("me_prompts")
        client = app.test_client()
        _login(client, user)
        patch_resp = client.patch(
            "/api/v1/users/me",
            json={
                "summary_prompt": "Keep it crisp",
                "title_prompt": "Short noun phrase",
                "summary_include_notes": True,
                "summary_include_timestamps": True,
                "transcription_hotwords": "Speakr, Ambrose",
                "transcription_initial_prompt": "Product sync",
            },
        )
        assert patch_resp.status_code == 200, patch_resp.get_data(as_text=True)
        prefs = client.get("/api/v1/users/me").get_json()["preferences"]
        assert prefs["summary_prompt"] == "Keep it crisp"
        assert prefs["title_prompt"] == "Short noun phrase"
        assert prefs["summary_include_notes"] is True
        assert prefs["summary_include_timestamps"] is True
        assert prefs["transcription_hotwords"] == "Speakr, Ambrose"
        assert prefs["transcription_initial_prompt"] == "Product sync"
        db.session.delete(db.session.get(User, user.id))
        db.session.commit()


def test_openapi_documents_users_me():
    with app.app_context():
        client = app.test_client()
        resp = client.get("/api/v1/openapi.json")
        assert resp.status_code == 200
        schema = resp.get_json()
        assert "/users/me" in schema["paths"]
        path = schema["paths"]["/users/me"]
        assert "get" in path
        assert "Users" in path["get"]["tags"]


def teardown_module(module):
    with app.app_context():
        for u in User.query.filter(User.username.like("me_%")).all():
            db.session.delete(u)
        for g in Group.query.filter(Group.name.like("group_%")).all():
            db.session.delete(g)
        db.session.commit()


if __name__ == "__main__":
    test_users_me_returns_authenticated_user()
    test_users_me_includes_group_memberships()
    test_users_me_requires_auth()
    test_openapi_documents_users_me()
    print("All /api/v1/users/me tests passed.")
