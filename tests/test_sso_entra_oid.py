"""SSO access tokens from Microsoft Entra ID (#569).

Entra makes ``sub`` pairwise per application, so the access token that Open
WebUI gets for an API exposed for Speakr can carry another ``sub`` than the
ID token of the user's Speakr sign-in. With sso_api_subject_claim=oid, such a
token is matched by its ``tid`` and ``oid`` claims against the key stored at
the sign-in. The fake provider and the users come from
tests/test_sso_access_tokens.py.

SHARED-DB: the setting row is restored afterwards; users are removed by the
imported world fixture or here.
"""

import json
import logging
import os
import secrets
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.sso_support import CLIENT, ISSUER, _alice, _b64, _bearer, provider, settings, world  # noqa: F401  (fixtures)

from src.app import app, db  # noqa: E402
from src.auth import sso  # noqa: E402
from src.auth import sso_access_tokens as sat  # noqa: E402
from src.models import SystemSetting, User  # noqa: E402

KEY = "sso_api_subject_claim"
TID = "72f988bf-86f1-41af-91ab-2d7cd011db47"
OID = "690222be-ff1a-4d56-abd1-7e4f7d38e474"


@pytest.fixture
def entra(world):
    """Alice has the object key of an earlier Entra sign-in; oid matching is on."""
    with app.app_context():
        row = SystemSetting.query.filter_by(key=KEY).first()
        saved = (row.value, row.setting_type) if row is not None else None
        SystemSetting.set_setting(KEY, None, None, "string")
        user = db.session.get(User, _alice(world)[0])
        user.sso_object_id = f"{TID}:{OID}"
        db.session.commit()
    world["settings"].setenv("SSO_API_SUBJECT_CLAIM", "oid")
    yield world
    with app.app_context():
        if saved is not None:
            SystemSetting.set_setting(KEY, saved[0], None, saved[1])
        else:
            row = SystemSetting.query.filter_by(key=KEY).first()
            if row is not None:
                db.session.delete(row)
                db.session.commit()


def _api_token(world, **claims):
    """A v2.0 access token for the Speakr API, requested by Open WebUI."""
    body = {"sub": "pairwise-sub-for-the-api", "aud": "speakr-api-guid", "azp": CLIENT,
            "tid": TID, "oid": OID, "ver": "2.0", "scp": "access_as_user"}
    body.update(claims)
    return world["provider"].token(body.pop("sub"), **body)


def _me(world, token):
    return world["client"].get("/api/v1/users/me", headers=_bearer(token))


def test_token_with_another_sub_is_matched_by_tid_and_oid(entra):
    resp = _me(entra, _api_token(entra))
    assert resp.status_code == 200
    assert resp.get_json()["username"] == _alice(entra)[2]


def test_sub_still_matches_first_with_oid_on(entra):
    _, sub, username = _alice(entra)
    resp = _me(entra, _api_token(entra, sub=sub, oid="another-oid"))
    assert resp.status_code == 200
    assert resp.get_json()["username"] == username


@pytest.mark.parametrize("value", ["", "sub", "SUB", "email", "nonsense"])
def test_oid_is_not_used_unless_set(entra, value):
    entra["settings"].setenv("SSO_API_SUBJECT_CLAIM", value)
    assert sat.subject_claim() == "sub"
    assert _me(entra, _api_token(entra)).status_code == 401


def test_system_setting_turns_oid_matching_on(entra):
    entra["settings"].setenv("SSO_API_SUBJECT_CLAIM", "sub")
    with app.app_context():
        SystemSetting.set_setting(KEY, "oid", None, "string")
    assert _me(entra, _api_token(entra)).status_code == 200


@pytest.mark.parametrize("claims", [
    {"tid": "00000000-0000-0000-0000-000000000000"},   # same oid, other tenant
    {"oid": "11111111-1111-1111-1111-111111111111"},   # other user
    {"oid": None},
    {"tid": None},
    {"oid": 123},
])
def test_tid_and_oid_must_both_match(entra, claims):
    assert _me(entra, _api_token(entra, **claims)).status_code == 401


def test_email_is_not_used_with_oid_on(entra):
    with app.app_context():
        email = db.session.get(User, _alice(entra)[0]).email
    tok = _api_token(entra, oid="22222222-2222-2222-2222-222222222222", email=email,
                     email_verified=True)
    assert _me(entra, tok).status_code == 401


def test_other_checks_still_apply_with_oid_on(entra):
    assert _me(entra, _api_token(entra, azp="not-allowed")).status_code == 401
    assert _me(entra, _api_token(entra, iss="https://sts.windows.net/x/")).status_code == 401
    assert _me(entra, _api_token(entra, nonce="n")).status_code == 401


def test_v1_token_is_refused_with_a_hint(entra, caplog):
    tok = _api_token(entra, iss=f"https://sts.windows.net/{TID}/", ver="1.0", azp=None,
                     appid=CLIENT, aud="api://speakr")
    with caplog.at_level(logging.INFO, logger="src.auth.sso_access_tokens"):
        assert _me(entra, tok).status_code == 401
    assert "requestedAccessTokenVersion" in caplog.text


def test_graph_token_with_nonce_header_is_refused_with_a_hint(entra, caplog):
    # A Graph token cannot be verified: its signature covers a hashed nonce.
    claims = {"iss": ISSUER, "sub": "x", "aud": "00000003-0000-0000-c000-000000000000",
              "azp": CLIENT, "tid": TID, "oid": OID, "exp": 9999999999, "iat": 1}
    header = {"alg": "RS256", "typ": "JWT", "kid": "rsa-1", "nonce": "abc"}
    tok = ".".join([_b64(json.dumps(header).encode()), _b64(json.dumps(claims).encode()),
                    _b64(secrets.token_bytes(256))])
    with caplog.at_level(logging.INFO, logger="src.auth.sso_access_tokens"):
        assert _me(entra, tok).status_code == 401
    assert "Microsoft Graph" in caplog.text


@pytest.mark.parametrize("claims, key", [
    ({"tid": TID, "oid": OID}, f"{TID}:{OID}"),
    ({"tid": f" {TID} ", "oid": OID}, f"{TID}:{OID}"),
    ({"oid": OID}, None),
    ({"tid": TID}, None),
    ({"tid": "a:b", "oid": OID}, None),
    ({"tid": TID, "oid": ""}, None),
    ({"tid": TID, "oid": ["x"]}, None),
    ({"tid": TID, "oid": "x" * 101}, None),
])
def test_object_key(claims, key):
    assert sat.object_key(claims) == key


# --- Stored at the SSO sign-in ---------------------------------------------------

@pytest.fixture
def signin(settings):
    made = []
    yield made
    with app.app_context():
        db.session.rollback()
        for uid in dict.fromkeys(made):
            obj = db.session.get(User, uid)
            if obj is not None:
                db.session.delete(obj)
        db.session.commit()


def _sign_in(made, **claims):
    with app.app_context():
        user = sso.create_or_update_sso_user(claims)
        made.append(user.id)
        return user.id, user.sso_object_id


def test_sign_in_stores_the_object_key(signin):
    n = secrets.token_hex(4)
    tid, oid = f"tid-{n}", f"oid-{n}"
    uid, key = _sign_in(signin, sub=f"s-{n}", email=f"e-{n}@local.test", email_verified=True,
                        tid=tid, oid=oid)
    assert key == f"{tid}:{oid}"
    # A later sign-in keeps it, and updates it for the same subject.
    again, key = _sign_in(signin, sub=f"s-{n}", tid=tid, oid=f"oid2-{n}")
    assert again == uid and key == f"{tid}:oid2-{n}"


def test_sign_in_without_oid_stores_nothing(signin):
    n = secrets.token_hex(4)
    _, key = _sign_in(signin, sub=f"s-{n}", email=f"e-{n}@local.test", email_verified=True)
    assert key is None


def test_sign_in_moves_the_object_key_from_another_account(signin):
    n = secrets.token_hex(4)
    first, _ = _sign_in(signin, sub=f"old-{n}", email=f"a-{n}@local.test", email_verified=True,
                        tid="t", oid=f"o-{n}")
    second, key = _sign_in(signin, sub=f"new-{n}", email=f"b-{n}@local.test", email_verified=True,
                           tid="t", oid=f"o-{n}")
    assert second != first and key == f"t:o-{n}"
    with app.app_context():
        assert db.session.get(User, first).sso_object_id is None


def test_sign_in_without_an_object_key_clears_a_stale_object_id(signin):
    n = secrets.token_hex(4)
    sub = f"s-{n}"
    uid, key = _sign_in(signin, sub=sub, email=f"e-{n}@local.test", email_verified=True,
                        tid="old-tid", oid=f"old-oid-{n}")
    assert key == f"old-tid:old-oid-{n}"
    again, key = _sign_in(signin, sub=sub)
    assert again == uid and key is None
    with app.app_context():
        user = db.session.get(User, uid)
        assert user.sso_object_id is None
        assert (user.sso_provider, user.sso_issuer, user.sso_subject) == ("SSO", ISSUER, sub)


def test_email_link_without_an_object_key_clears_a_stale_object_id(signin):
    n = secrets.token_hex(4)
    sub = f"new-{n}"
    email = f"e-{n}@local.test"
    with app.app_context():
        local = User(username=f"local-{n}", email=email, password="x",
                     sso_object_id=f"old-tid:old-oid-{n}")
        db.session.add(local)
        db.session.commit()
        uid = local.id
        signin.append(uid)
    linked, key = _sign_in(signin, sub=sub, email=email, email_verified=True)
    assert linked == uid and key is None
    with app.app_context():
        user = db.session.get(User, uid)
        assert (user.sso_provider, user.sso_issuer, user.sso_subject, user.sso_object_id) == (
            "SSO", ISSUER, sub, None)


@pytest.mark.parametrize("mismatch", ["provider", "issuer"])
def test_oid_fallback_is_refused_for_another_provider_or_issuer(entra, mismatch):
    uid = _alice(entra)[0]
    with app.app_context():
        user = db.session.get(User, uid)
        if mismatch == "provider":
            user.sso_provider = "Keycloak"
        else:
            user.sso_issuer = "https://other.example.test"
        db.session.commit()
    assert _me(entra, _api_token(entra)).status_code == 401


def test_oid_fallback_accepts_a_stored_issuer_with_a_trailing_slash(entra):
    uid, _, username = _alice(entra)
    with app.app_context():
        user = db.session.get(User, uid)
        user.sso_issuer = ISSUER + "/"
        db.session.commit()
    resp = _me(entra, _api_token(entra))
    assert resp.status_code == 200 and resp.get_json()["username"] == username


# --- Group rules (#839) ----------------------------------------------------------

GROUP_ID = "0b3f2c1e-7a55-4d0e-9c0a-2f1f6c1d9e11"


def test_oid_matched_token_with_a_group_object_id(entra):
    entra["settings"].setenv("SSO_ALLOWED_GROUPS", GROUP_ID)
    assert _me(entra, _api_token(entra, groups=["11111111-2222-3333-4444-555555555555", GROUP_ID])).status_code == 200
    assert _me(entra, _api_token(entra, groups=["11111111-2222-3333-4444-555555555555"])).status_code == 401
    # Object IDs are compared without case, as every group name is.
    assert _me(entra, _api_token(entra, groups=[GROUP_ID.upper()])).status_code == 200


def test_oid_matched_token_with_app_roles(entra):
    entra["settings"].setenv("SSO_GROUPS_CLAIM", "roles")
    entra["settings"].setenv("SSO_ALLOWED_GROUPS", "Speakr.User")
    assert _me(entra, _api_token(entra, roles=["Speakr.User"])).status_code == 200
    assert _me(entra, _api_token(entra, roles=["Other.Role"])).status_code == 401
    assert _me(entra, _api_token(entra, groups=["Speakr.User"])).status_code == 401


def test_oid_matched_token_in_the_overage_shape_is_refused_with_a_hint(entra, caplog):
    entra["settings"].setenv("SSO_ALLOWED_GROUPS", GROUP_ID)
    token = _api_token(entra, _claim_names={"groups": "src1"},
                       _claim_sources={"src1": {"endpoint": "https://graph.microsoft.com/v1.0/users/x/getMemberObjects"}})
    with caplog.at_level(logging.INFO):
        assert _me(entra, token).status_code == 401
    assert "too many groups" in caplog.text and "SSO_GROUPS_CLAIM=roles" in caplog.text

