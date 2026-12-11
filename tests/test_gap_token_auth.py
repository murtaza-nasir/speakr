"""Token answers that no test read (src/utils/token_auth.py).

A mutation run found them: a request with both a browser session and a
token, the message of the insufficient_scope answer and its WWW-Authenticate
header for one, several and no scopes, the marks a ?token= leaves while
query tokens are off, a token sent to a public route, the audit row of a
token's first use, and an SSO access token on a route of the web interface
while the CSRF check is on.

SHARED-DB: users and tokens are removed afterwards; the query-token setting
is put back.
"""

import pytest

from src.models import APIToken, Recording, SystemSetting
from src.utils.token_auth import scope_error_response
from tests.audit_log_support import (anonymous_client, api_token, app, audit, bearer, client_for, db, make_user,
                                     max_id, remove_users, reset_audit_settings, rows_after)
# The fake identity provider and its users (fixtures)
from tests.test_sso_access_tokens import provider, settings, world  # noqa: F401

app.config["WTF_CSRF_ENABLED"] = False


@pytest.fixture
def created():
    with app.app_context():
        reset_audit_settings()
        audit.flush()
        audit.reset_memory()
        users = []
        yield users
        audit.flush()
        remove_users(users)


@pytest.fixture
def query_tokens_off(monkeypatch):
    """api_query_tokens_enabled without a saved value and without .env: off."""
    key = "api_query_tokens_enabled"
    monkeypatch.delenv("API_QUERY_TOKENS_ENABLED", raising=False)
    with app.app_context():
        row = SystemSetting.query.filter_by(key=key).first()
        before = None if row is None else (row.value, row.setting_type)
        SystemSetting.set_setting(key, None, setting_type="boolean")
    yield
    with app.app_context():
        db.session.rollback()
        if before is None:
            SystemSetting.query.filter_by(key=key).delete()
            db.session.commit()
        else:
            SystemSetting.set_setting(key, before[0], setting_type=before[1])


# --- a session and a token -------------------------------------------------------

def test_a_request_with_a_session_and_a_token_is_a_session_request(created):
    user = make_user(created)
    plain, token_id = api_token(user, scopes='["read"]')
    alone = anonymous_client().get("/api/v1/tokens/current", headers=bearer(plain))
    assert alone.status_code == 200 and alone.get_json()["id"] == token_id
    # The same token beside a browser session authenticates nothing: the
    # request has no current token, and the scopes of the token do not apply.
    client = client_for(user)
    both = client.get("/api/v1/tokens/current", headers=bearer(plain))
    assert both.status_code == 404 and both.get_json()["code"] == "not_found"
    assert client.get("/api/recordings", headers=bearer(plain)).status_code == 200


# --- insufficient_scope ----------------------------------------------------------

@pytest.mark.parametrize("method,path,required,message,challenge", [
    ("patch", "/api/v1/recordings/999999999", ["write"], "This token does not have the 'write' scope",
     'Bearer error="insufficient_scope", scope="write"'),
    # A route of the web interface has no scope: no scoped token reaches it
    ("get", "/api/recordings", [], "This token cannot be used on this route; use a full-access token or a session",
     'Bearer error="insufficient_scope"'),
])
def test_a_scoped_token_is_told_what_it_lacks(created, method, path, required, message, challenge):
    plain, _ = api_token(make_user(created), scopes='["read"]')
    resp = getattr(anonymous_client(), method)(path, headers=bearer(plain), json={"title": "x"})
    assert resp.status_code == 403
    assert resp.get_json() == {"error": message, "code": "insufficient_scope", "required_scopes": required,
                               "token_scopes": ["read"]}
    assert resp.headers["WWW-Authenticate"] == challenge


def test_several_missing_scopes_are_listed_in_order(created):
    _, token_id = api_token(make_user(created), scopes='["read"]')
    with app.test_request_context("/api/v1/recordings"):
        resp = scope_error_response({"write", "delete"}, db.session.get(APIToken, token_id))
    assert resp.status_code == 403
    assert resp.get_json() == {"error": "This token does not have the scopes delete, write",
                               "code": "insufficient_scope", "required_scopes": ["delete", "write"],
                               "token_scopes": ["read"]}
    assert resp.headers["WWW-Authenticate"] == 'Bearer error="insufficient_scope", scope="delete write"'


# --- ?token= while query tokens are off ---------------------------------------------

def test_a_refused_query_token_is_marked_deprecated_and_a_preflight_is_not_refused(created, query_tokens_off):
    plain, _ = api_token(make_user(created))
    client = anonymous_client()
    refused = client.get(f"/api/v1/recordings?token={plain}")
    assert refused.status_code == 401 and refused.get_json()["code"] == "query_token_disabled"
    assert refused.headers.get("Deprecation") == "true"
    # A CORS preflight authenticates nothing and is answered as one
    preflight = client.options(f"/api/v1/recordings?token={plain}")
    assert preflight.status_code == 200
    assert preflight.headers.get("Deprecation") == "true"


def test_a_token_sent_to_a_public_route_is_ignored(created, query_tokens_off):
    plain, token_id = api_token(make_user(created))
    client = anonymous_client()
    for kwargs in ({"query_string": {"token": plain}}, {"headers": bearer(plain)}):
        resp = client.get("/api/v1/sso/status", **kwargs)
        assert resp.status_code == 200, resp.get_data(as_text=True)
        assert "Deprecation" not in resp.headers
    db.session.rollback()
    assert db.session.get(APIToken, token_id).last_used_at is None


# --- the audit row of the first use ---------------------------------------------------

def test_the_first_use_of_a_token_is_recorded_once_with_its_id(created):
    user = make_user(created)
    plain, token_id = api_token(user)
    start = max_id()
    assert anonymous_client().get("/api/v1/users/me", headers=bearer(plain)).status_code == 200
    [row] = rows_after(start, event="token.first_used")
    assert row.details == {"token_id": token_id}
    assert (row.actor_kind, row.actor_token_id, row.actor_user_id) == ("api_token", token_id, user.id)
    # Two requests can both read the token before either stores its first
    # use; the second finds last_used_at empty too and must not add a row.
    token = db.session.get(APIToken, token_id)
    assert token.last_used_at is not None
    token.last_used_at = None
    db.session.commit()
    assert anonymous_client().get("/api/v1/users/me", headers=bearer(plain)).status_code == 200
    assert len(rows_after(start, event="token.first_used")) == 1
    assert db.session.get(APIToken, token_id).last_used_at is not None


# --- an SSO access token and the CSRF check ----------------------------------------------

def test_an_sso_access_token_on_a_web_route_is_refused_for_its_scope(world, monkeypatch):  # noqa: F811
    """With the CSRF check on, a valid SSO access token in a header counts
    as a token: the answer names the scope, as for a scoped API token, and
    is not the 401 of an unknown token."""
    _, subject, _ = world["users"]["alice"]
    monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", True)
    resp = world["client"].post("/save", json={"id": world["rec"], "title": "Renamed"},
                                headers=bearer(world["provider"].token(subject)))
    assert resp.status_code == 403, resp.get_data(as_text=True)
    assert resp.get_json()["code"] == "insufficient_scope"
    with app.app_context():
        assert db.session.get(Recording, world["rec"]).title == "Original title"
