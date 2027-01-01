"""A session cookie that signs nobody in changes nothing for an API token.

The cookie of a deleted account, or one from before the password was last
set, still holds a user id. The scope checks read that id as "a browser
session", while Flask-Login loaded nobody for it and signed the owner of the
token in: a token with one scope then had full access.
"""

import json
import re
import secrets
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from src.app import app, bcrypt, db
from src.models import APIToken, Recording, User
from src.utils.token_auth import hash_token

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def csrf_on():
    before = app.config.get("WTF_CSRF_ENABLED")
    app.config["WTF_CSRF_ENABLED"] = True  # as in production
    yield
    app.config["WTF_CSRF_ENABLED"] = before


@pytest.fixture
def world():
    made = []

    def user(**fields):
        name = f"stale_{secrets.token_hex(5)}"
        with app.app_context():
            row = User(username=name, email=f"{name}@local.test",
                       password=bcrypt.generate_password_hash("x").decode(), **fields)
            db.session.add(row)
            db.session.commit()
            made.append(row.id)
            return row.id

    yield user
    with app.app_context():
        db.session.rollback()
        for uid in made:
            Recording.query.filter_by(user_id=uid).delete()
            APIToken.query.filter_by(user_id=uid).delete()
            row = db.session.get(User, uid)
            if row is not None:
                db.session.delete(row)
        db.session.commit()


def _token(user_id, scopes, days=None):
    plain = f"tok-{secrets.token_urlsafe(16)}"
    with app.app_context():
        db.session.add(APIToken(user_id=user_id, token_hash=hash_token(plain), name="t",
                                scopes=None if scopes is None else json.dumps(sorted(scopes)),
                                expires_at=datetime.utcnow() + timedelta(days=days) if days else None))
        db.session.commit()
    return {"Authorization": f"Bearer {plain}"}


def _client(session_id):
    client = app.test_client()
    with client.session_transaction() as s:
        s["_user_id"] = session_id
        s["_fresh"] = True
    return client


def _stale(user, kind):
    """A client whose session cookie is valid in form and signs nobody in."""
    uid = user()
    if kind == "password changed":
        with app.app_context():
            db.session.get(User, uid).end_all_sessions()
            db.session.commit()
        client = _client(str(uid))
    else:
        client = _client(str(uid + 1_000_000))
    assert client.get("/api/recordings").status_code == 401
    return client


KINDS = ["password changed", "account deleted"]


@pytest.mark.parametrize("kind", KINDS)
def test_a_read_token_stays_a_read_token(world, kind):
    owner = world(is_admin=True)
    read = _token(owner, ["read"])
    with app.app_context():
        rec = Recording(user_id=owner, title="Private", status="COMPLETED", original_filename="a.wav",
                        transcription="text")
        db.session.add(rec)
        db.session.commit()
        rec_id = rec.id
    client = _stale(world, kind)
    assert client.get("/api/v1/recordings", headers=read).status_code == 200
    assert client.post("/api/v1/tokens", json={"name": "x"}, headers=read).status_code == 403
    assert client.delete(f"/api/v1/recordings/{rec_id}", headers=read).status_code == 403
    assert client.get("/admin/users", headers=read).status_code == 403
    with app.app_context():
        assert db.session.get(Recording, rec_id) is not None
        assert APIToken.query.filter_by(user_id=owner).count() == 1


@pytest.mark.parametrize("kind", KINDS)
def test_the_ceiling_for_new_tokens_holds(world, kind):
    owner = world()
    client = _stale(world, kind)
    wider = client.post("/api/v1/tokens", json={"name": "x"}, headers=_token(owner, ["account"]))
    longer = client.post("/api/v1/tokens", json={"name": "x"}, headers=_token(owner, None, days=1))
    assert wider.status_code == 403 and wider.get_json()["code"] == "token_scopes_exceed_token"
    assert longer.status_code == 403 and longer.get_json()["code"] == "token_expiry_exceeds_token"


@pytest.mark.parametrize("kind", KINDS)
def test_a_stale_cookie_changes_no_answer_of_any_route(world, kind):
    """Every route and method, with a token that has no useful scope. A
    refusal comes before the view, so no request here has an effect."""
    owner = world(is_admin=True)
    head = _token(owner, ["voice"])
    stale, plain = _stale(world, kind), app.test_client()
    different, compared = [], 0
    for rule in app.url_map.iter_rules():
        view = app.view_functions[rule.endpoint]
        required = getattr(view, "_required_scopes", None)
        if rule.endpoint == "static" or getattr(view, "_public_route", False) \
                or required is not None and required <= {"voice"}:
            continue
        path = re.sub(r"<[^>]+>", "1", rule.rule)
        for method in rule.methods - {"HEAD", "OPTIONS"}:
            expected = plain.open(path, method=method, headers=head).status_code
            assert expected == 403, (method, path, expected)
            compared += 1
            got = stale.open(path, method=method, headers=head).status_code
            if got != expected:
                different.append((method, path, got))
    assert compared > 300
    assert different == []


def test_a_live_session_still_comes_before_the_token(world):
    """The session decides, and the request acts as its user."""
    signed_in, other = world(), world()
    client = _client(str(signed_in))
    answer = client.get("/api/v1/users/me", headers=_token(other, ["read"]))
    assert answer.status_code == 200 and answer.get_json()["id"] == signed_in


def test_one_function_decides_between_session_and_token():
    """A second place that reads the id would bring the flaw back."""
    # sso_logout.py only writes the id, with the SSO session, after login_user.
    allowed = {"src/utils/token_auth.py", "src/services/session_policy.py", "src/auth/sso_logout.py"}
    pattern = re.compile(r"""session(?:\.get\(|\[)\s*['"]_user_id['"]""")
    found = {str(p.relative_to(ROOT)) for p in (ROOT / "src").rglob("*.py")
             if pattern.search(p.read_text(encoding="utf-8"))}
    assert found == allowed, found
