"""SSO sign-in through the real Authlib client against a local OpenID provider.

The other SSO tests mock Authlib. These run the whole exchange: discovery,
the token request, ID token signature and claim checks, and the sign-in.
They guard Authlib upgrades: a provider that puts client_id in the JWS
header must still sign in (#298), and forged or mismatched ID tokens must
not. The group rules (#839) run here against the same provider: the group
claim in the ID token or only at the UserInfo endpoint, SSO_ALLOWED_GROUPS,
SSO_ADMIN_GROUPS and SSO_SCOPES.
"""
import base64
import hashlib
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from src.app import app, db
from src.models import SSOBrowserSession, User

CLIENT_ID = "speakr-test"
CLIENT_SECRET = "test-secret"


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _int_b64(n):
    return _b64(n.to_bytes((n.bit_length() + 7) // 8, "big"))


class Provider:
    """A minimal OpenID provider; `next_token` shapes the next ID token."""

    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.next_token = {}
        self.nonce = None
        self.claims = {}
        self.userinfo_calls = 0
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/.well-known/openid-configuration":
                    self._json(provider.metadata())
                elif self.path == "/jwks":
                    pub = provider.key.public_key().public_numbers()
                    self._json({"keys": [{"kty": "RSA", "kid": "k1", "use": "sig", "alg": "RS256",
                                          "n": _int_b64(pub.n), "e": _int_b64(pub.e)}]})
                elif self.path == "/userinfo":
                    provider.userinfo_calls += 1
                    self._json(provider.claims)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode()
                if self.path == "/token":
                    provider.last_token_request = parse_qs(body)
                    self._json({"access_token": "at", "token_type": "Bearer", "expires_in": 300,
                                "id_token": provider.id_token()})
                else:
                    self.send_response(404)
                    self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.issuer = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def metadata(self):
        return {"issuer": self.issuer,
                "authorization_endpoint": self.issuer + "/authorize",
                "token_endpoint": self.issuer + "/token",
                "userinfo_endpoint": self.issuer + "/userinfo",
                "jwks_uri": self.issuer + "/jwks",
                "id_token_signing_alg_values_supported": ["RS256"],
                "response_types_supported": ["code"],
                "subject_types_supported": ["public"]}

    def id_token(self):
        spec = self.next_token
        now = int(time.time())
        claims = {"iss": self.issuer, "aud": CLIENT_ID, "iat": now, "exp": now + 300,
                  "nonce": self.nonce, **self.claims}
        claims.update(spec.get("claims", {}))
        # Claims the provider publishes only at the UserInfo endpoint.
        for name in spec.get("userinfo_only", ()):
            claims.pop(name, None)
        header = {"alg": spec.get("alg", "RS256"), "kid": "k1", "typ": "JWT", **spec.get("header", {})}
        signing_input = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(claims).encode())}"
        if header["alg"] == "none":
            return signing_input + "."
        key = self.other_key if spec.get("foreign_key") else self.key
        signature = key.sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())
        return f"{signing_input}.{_b64(signature)}"


@pytest.fixture(scope="module")
def provider():
    p = Provider()
    yield p
    p.server.shutdown()


@pytest.fixture
def sso(provider, monkeypatch):
    import src.auth.sso as sso_module
    monkeypatch.setenv("ENABLE_SSO", "true")
    monkeypatch.setenv("SSO_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("SSO_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.setenv("SSO_DISCOVERY_URL", provider.issuer + "/.well-known/openid-configuration")
    monkeypatch.setenv("SSO_REDIRECT_URI", "http://localhost/auth/sso/callback")
    monkeypatch.setenv("SSO_AUTO_REGISTER", "true")
    monkeypatch.setenv("AUTHLIB_INSECURE_TRANSPORT", "1")
    monkeypatch.setattr(sso_module, "_oauth", None)
    suffix = uuid.uuid4().hex[:8]
    provider.claims = {"sub": f"oidc-{suffix}", "email": f"oidc_{suffix}@local.test",
                       "email_verified": True, "preferred_username": f"oidc_{suffix}", "name": "OIDC Test"}
    provider.next_token = {}
    provider.userinfo_calls = 0
    for name in ("SSO_GROUPS_CLAIM", "SSO_ALLOWED_GROUPS", "SSO_ADMIN_GROUPS", "SSO_SCOPES"):
        monkeypatch.delenv(name, raising=False)
    yield provider
    sso_module._oauth = None
    with app.app_context():
        user = User.query.filter_by(sso_subject=provider.claims["sub"]).first()
        if user:
            SSOBrowserSession.query.filter_by(user_id=user.id).delete()
            db.session.delete(user)
            db.session.commit()


def _sign_in(provider, **token):
    """Start a sign-in, let the provider issue an ID token shaped by `token`,
    and return whether the browser ended up signed in."""
    return _sign_in_client(provider, **token)[0]


def _sign_in_client(provider, **token):
    """As _sign_in, and also the client and the authorization request."""
    client = app.test_client()
    start = client.get("/auth/sso/login")
    assert start.status_code == 200
    body = start.get_data(as_text=True)
    url = body.split('url=', 1)[1].split('"', 1)[0].replace("&amp;", "&")
    query = parse_qs(urlparse(url).query)
    assert query["client_id"] == [CLIENT_ID]
    provider.nonce = query["nonce"][0]
    provider.next_token = token
    client.get(f"/auth/sso/callback?code=c&state={query['state'][0]}")
    with client.session_transaction() as session:
        return session.get("_user_id") is not None, client, query


def test_valid_id_token_signs_in(sso):
    assert _sign_in(sso)


def test_pkce_challenge_and_verifier_are_sent(sso):
    """RFC 7636: the authorize request carries an S256 challenge and the token
    exchange the verifier it was derived from. IdPs that enforce PKCE (kanidm
    by default) refuse the login without it."""
    client = app.test_client()
    body = client.get("/auth/sso/login").get_data(as_text=True)
    url = body.split('url=', 1)[1].split('"', 1)[0].replace("&amp;", "&")
    query = parse_qs(urlparse(url).query)
    assert query["code_challenge_method"] == ["S256"]
    challenge = query["code_challenge"][0]
    sso.nonce = query["nonce"][0]
    sso.last_token_request = None
    client.get(f"/auth/sso/callback?code=c&state={query['state'][0]}")
    verifier = sso.last_token_request["code_verifier"][0]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    assert _b64(digest) == challenge


def test_client_id_in_the_jws_header_still_signs_in(sso):
    """CAS puts client_id in the ID token header; Authlib 1.7 refused it (#298)."""
    assert _sign_in(sso, header={"client_id": CLIENT_ID})


def test_wrong_nonce_is_refused(sso):
    assert not _sign_in(sso, claims={"nonce": "not-the-nonce"})


def test_nonce_cannot_be_switched_off_by_the_token(sso):
    """A token claiming nonce_supported=false must not skip the nonce check."""
    assert not _sign_in(sso, claims={"nonce": "not-the-nonce", "nonce_supported": False})


def test_token_signed_with_another_key_is_refused(sso):
    assert not _sign_in(sso, foreign_key=True)


def test_unsigned_token_is_refused(sso):
    assert not _sign_in(sso, alg="none")


def test_token_for_another_client_is_refused(sso):
    assert not _sign_in(sso, claims={"aud": "another-client"})


def test_token_from_another_issuer_is_refused(sso):
    assert not _sign_in(sso, claims={"iss": "https://evil.example"})


def test_expired_token_is_refused(sso):
    assert not _sign_in(sso, claims={"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200})


# --- Group rules (#839) -------------------------------------------------------

def _account(provider):
    with app.app_context():
        db.session.rollback()
        return User.query.filter_by(sso_subject=provider.claims["sub"]).first()


def _flashes(client):
    with client.session_transaction() as session:
        return [message for _category, message in session.get("_flashes", [])]


@pytest.fixture
def another_admin():
    """An administrator besides the account of the sign-in."""
    suffix = uuid.uuid4().hex[:8]
    with app.app_context():
        user = User(username=f"oidcadm_{suffix}", email=f"oidcadm_{suffix}@local.test",
                    password="x", is_admin=True)
        db.session.add(user)
        db.session.commit()
        uid = user.id
    yield uid
    with app.app_context():
        db.session.rollback()
        SSOBrowserSession.query.filter_by(user_id=uid).delete()
        user = db.session.get(User, uid)
        if user is not None:
            db.session.delete(user)
            db.session.commit()


def test_without_group_settings_nothing_changes(sso):
    """The scopes are the default, the group claim is not looked at, the
    UserInfo endpoint is not asked for it, and the admin right stays."""
    signed_in, _client, query = _sign_in_client(sso)
    assert signed_in
    assert query["scope"] == ["openid email profile"]
    assert sso.userinfo_calls == 0
    assert _account(sso).is_admin is False
    with app.app_context():
        User.query.filter_by(sso_subject=sso.claims["sub"]).update({"is_admin": True})
        db.session.commit()
    sso.claims["groups"] = ["anything"]
    assert _sign_in(sso)
    assert _account(sso).is_admin is True
    assert sso.userinfo_calls == 0


def test_scopes_setting_is_sent_in_the_authorization_request(sso, monkeypatch):
    monkeypatch.setenv("SSO_SCOPES", "openid email profile groups offline_access")
    signed_in, _client, query = _sign_in_client(sso)
    assert signed_in
    assert query["scope"] == ["openid email profile groups offline_access"]


def test_scopes_setting_always_has_openid(sso, monkeypatch):
    monkeypatch.setenv("SSO_SCOPES", "email,groups")
    assert _sign_in_client(sso)[2]["scope"] == ["openid email groups"]


def test_member_of_an_allowed_group_signs_in(sso, monkeypatch):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "speakr-users, staff")
    sso.claims["groups"] = ["everyone", "staff"]
    assert _sign_in(sso)
    assert _account(sso) is not None
    assert sso.userinfo_calls == 0


def test_user_outside_the_allowed_groups_is_refused_and_gets_no_account(sso, monkeypatch):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "speakr-users, staff")
    sso.claims["groups"] = ["everyone", "guests"]
    signed_in, client, _query = _sign_in_client(sso)
    assert not signed_in
    assert _account(sso) is None
    with app.app_context():
        assert User.find_by_email(sso.claims["email"]) is None
    assert _flashes(client) == ["Your account is not in a group that is allowed to sign in with SSO"]


def test_missing_group_claim_is_refused(sso, monkeypatch):
    """Neither the ID token nor the UserInfo endpoint has the claim."""
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    assert not _sign_in(sso)
    assert _account(sso) is None
    assert sso.userinfo_calls == 1


def test_entra_overage_shape_is_refused(sso, monkeypatch, caplog):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    sso.claims["_claim_names"] = {"groups": "src1"}
    sso.claims["_claim_sources"] = {"src1": {"endpoint": "https://graph.example/getMemberObjects"}}
    with caplog.at_level("WARNING", logger="src.auth.sso_groups"):
        assert not _sign_in(sso)
    assert _account(sso) is None
    assert "too many groups" in caplog.text


def test_groups_only_at_the_userinfo_endpoint(sso, monkeypatch):
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    sso.claims["groups"] = ["staff"]
    assert _sign_in(sso, userinfo_only=["groups"])
    assert sso.userinfo_calls == 1
    sso.claims["groups"] = ["guests"]
    assert not _sign_in(sso, userinfo_only=["groups"])


def test_roles_claim(sso, monkeypatch):
    """Microsoft Entra ID app roles: SSO_GROUPS_CLAIM=roles."""
    monkeypatch.setenv("SSO_GROUPS_CLAIM", "roles")
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "Speakr.User,Speakr.Admin")
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "Speakr.Admin")
    sso.claims["groups"] = ["Speakr.User"]  # not the configured claim
    assert not _sign_in(sso)
    sso.claims["roles"] = ["Speakr.User"]
    assert _sign_in(sso)
    assert _account(sso).is_admin is False
    sso.claims["roles"] = ["Speakr.Admin"]
    assert _sign_in(sso)
    assert _account(sso).is_admin is True


def test_nested_claim(sso, monkeypatch):
    """Keycloak realm roles: SSO_GROUPS_CLAIM=realm_access.roles."""
    monkeypatch.setenv("SSO_GROUPS_CLAIM", "realm_access.roles")
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "speakr-users")
    sso.claims["realm_access"] = {"roles": ["offline_access", "speakr-users"]}
    assert _sign_in(sso)
    sso.claims["realm_access"] = {"roles": ["offline_access"]}
    assert not _sign_in(sso)


def test_namespaced_claim(sso, monkeypatch):
    monkeypatch.setenv("SSO_GROUPS_CLAIM", "https://speakr.example.com/groups")
    monkeypatch.setenv("SSO_ALLOWED_GROUPS", "staff")
    sso.claims["https://speakr.example.com/groups"] = ["staff"]
    assert _sign_in(sso)


def test_admin_right_is_given_and_taken_away_at_sign_in(sso, monkeypatch, another_admin):
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    sso.claims["groups"] = ["staff", "speakr-admins"]
    assert _sign_in(sso)
    assert _account(sso).is_admin is True
    sso.claims["groups"] = ["staff"]
    assert _sign_in(sso)
    assert _account(sso).is_admin is False
    # Without SSO_ALLOWED_GROUPS, a sign-in without the claim is accepted,
    # and the account is not an administrator.
    sso.claims["groups"] = ["speakr-admins"]
    assert _sign_in(sso)
    del sso.claims["groups"]
    assert _sign_in(sso)
    assert _account(sso).is_admin is False


def test_last_administrator_keeps_the_admin_right_at_sign_in(sso, monkeypatch):
    monkeypatch.setenv("SSO_ADMIN_GROUPS", "speakr-admins")
    sso.claims["groups"] = ["speakr-admins"]
    assert _sign_in(sso)
    uid = _account(sso).id
    with app.app_context():
        others = [u.id for u in User.query.filter(User.is_admin.is_(True), User.id != uid).all()]
        User.query.filter(User.id.in_(others)).update({"is_admin": False}, synchronize_session=False)
        db.session.commit()
    try:
        sso.claims["groups"] = ["staff"]
        assert _sign_in(sso)
        assert _account(sso).is_admin is True
    finally:
        with app.app_context():
            db.session.rollback()
            User.query.filter(User.id.in_(others)).update({"is_admin": True}, synchronize_session=False)
            db.session.commit()
