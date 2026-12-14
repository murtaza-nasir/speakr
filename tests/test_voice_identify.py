"""Voice identification for API clients (#705): POST /api/v1/speakers/identify.

A client sends voice embeddings it computed; the answer names, per embedding,
the saved speaker of the token's owner whose voice profile matches. Each rule
of src/services/voice_identify.py has a test here that fails without it.

SHARED-DB: the users, tokens, speakers, samples and the embedding space made
here are removed afterwards.
"""

import json
import logging
import math
import os
import secrets
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import APIToken, Speaker, SpeakerVoiceSample, User, VoiceEmbeddingSpace
from src.services import voice_identify, voice_profiles
from src.utils import system_settings
from src.utils.token_auth import hash_token

from tests.audit_log_support import max_id, rows_after
from tests.support import LoginClient, login_client

app.config["WTF_CSRF_ENABLED"] = False

URL = "/api/v1/speakers/identify"
DIM = 8


def unit(index, dim=DIM):
    vector = [0.0] * dim
    vector[index] = 1.0
    return vector


def at_cosine(cosine, index=0, other=6, dim=DIM):
    """A unit vector whose cosine with unit(index) is exactly `cosine`."""
    vector = [0.0] * dim
    vector[index] = cosine
    vector[other] = math.sqrt(1.0 - cosine * cosine)
    return vector


def _h(plain):
    return {"Authorization": f"Bearer {plain}"}


@pytest.fixture
def world(monkeypatch):
    """Two accounts with the permission, a registered 8-dimensional space and
    voice profiles: Alice (axis 0), Bob (axis 1) and Carol (near axis 0) for
    the owner, Dana (axis 5) for the other account. The server setting is on."""
    made = {}
    monkeypatch.setenv("ENABLE_VOICE_IDENTIFY", "true")
    with app.app_context():
        space = VoiceEmbeddingSpace(dimension=DIM, canary_embedding=unit(7))
        db.session.add(space)
        db.session.commit()
        made["space"] = space.id
        for role in ("owner", "other"):
            name = f"voice_{secrets.token_hex(4)}"
            user = User(username=name, email=f"{name}@local.test", password="x", can_use_voice_identify=True)
            db.session.add(user)
            db.session.commit()
            made[role] = user.id

        def person(role, name, vector):
            speaker = Speaker(name=name, user_id=made[role])
            db.session.add(speaker)
            db.session.flush()
            unit_vector = voice_profiles.normalize(vector)
            db.session.add(SpeakerVoiceSample(
                user_id=made[role], speaker_id=speaker.id, embedding=voice_profiles.to_bytes(unit_vector),
                dimension=DIM, space_id=made["space"], source="confirmed", weight=1.0))
            db.session.commit()
            made[name] = speaker.id

        person("owner", "Alice", unit(0))
        person("owner", "Bob", unit(1))
        person("owner", "Carol", [1.0, 0, 0, 0.3, 0, 0, 0, 0])
        person("other", "Dana", unit(5))

    def token(scopes, role="owner"):
        plain = f"tok-{secrets.token_urlsafe(16)}"
        with app.app_context():
            row = APIToken(user_id=made[role], token_hash=hash_token(plain), name="t",
                           scopes=None if scopes is None else json.dumps(sorted(scopes)))
            db.session.add(row)
            db.session.commit()
            made.setdefault("token_ids", {})[plain] = row.id
        return plain

    made["token"] = token
    voice_profiles._calibration_cache.clear()
    with patch.object(voice_profiles, "current_space_id", lambda: made["space"]):
        yield made
    voice_profiles._calibration_cache.clear()
    with app.app_context():
        db.session.rollback()
        for role in ("owner", "other"):
            SpeakerVoiceSample.query.filter_by(user_id=made[role]).delete()
            Speaker.query.filter_by(user_id=made[role]).delete()
            APIToken.query.filter_by(user_id=made[role]).delete()
            db.session.delete(db.session.get(User, made[role]))
        db.session.delete(db.session.get(VoiceEmbeddingSpace, made["space"]))
        db.session.commit()


def post(plain, body, **kwargs):
    with app.test_client() as client:
        return client.post(URL, json=body, headers=_h(plain) if plain else {}, **kwargs)


def identify(world, embeddings, scopes=("voice",), role="owner", **extra):
    return post(world["token"](list(scopes) if scopes is not None else None, role),
                {"embeddings": embeddings, **extra})


# ------------------------------------------------------------------ the answer

def test_each_key_gets_the_matching_speaker_or_null(world):
    answer = identify(world, {"a": unit(0), "b": unit(1), "nobody": unit(4)})
    assert answer.status_code == 200
    assert answer.get_json() == {
        "space_id": world["space"],
        "dimension": DIM,
        "matches": {"a": {"speaker_id": world["Alice"], "name": "Alice"},
                    "b": {"speaker_id": world["Bob"], "name": "Bob"},
                    "nobody": None},
    }


def test_one_match_per_key_and_no_similarity(world):
    """Alice and Carol are both above the threshold for this voice; the answer
    holds the closer one only, as an object with the id and the name."""
    vector = unit(0)
    with app.app_context():
        both = voice_profiles.find_matches(vector, world["owner"], world["space"])
    assert {m["name"] for m in both} == {"Alice", "Carol"}
    answer = identify(world, {"a": vector})
    match = answer.get_json()["matches"]["a"]
    assert match == {"speaker_id": world["Alice"], "name": "Alice"}
    text = answer.get_data(as_text=True)
    assert "similarity" not in text and "confidence" not in text and "embedding_count" not in text


def test_a_voice_below_the_suggestion_threshold_is_not_matched(world):
    with app.app_context():
        threshold = voice_profiles.suggestion_threshold(world["space"])
    assert threshold == voice_profiles.DEFAULT_SUGGESTION_THRESHOLD
    # Bob is on axis 1; nobody else is near it.
    answer = identify(world, {"above": at_cosine(threshold + 0.02, index=1),
                              "below": at_cosine(threshold - 0.02, index=1)})
    matches = answer.get_json()["matches"]
    assert matches["above"] == {"speaker_id": world["Bob"], "name": "Bob"}
    assert matches["below"] is None


def test_the_threshold_is_the_one_of_the_speaker_suggestions(world):
    with patch.object(voice_profiles, "suggestion_threshold", lambda space_id: 0.95):
        answer = identify(world, {"near": at_cosine(0.90, index=1), "same": unit(1)})
    assert answer.get_json()["matches"] == {"near": None, "same": {"speaker_id": world["Bob"], "name": "Bob"}}


def test_only_the_speakers_of_the_token_owner_are_matched(world):
    mine = identify(world, {"dana": unit(5), "alice": unit(0)}, role="other").get_json()["matches"]
    assert mine == {"dana": {"speaker_id": world["Dana"], "name": "Dana"}, "alice": None}
    theirs = identify(world, {"dana": unit(5)}, role="owner").get_json()["matches"]
    assert theirs == {"dana": None}


def test_the_matcher_of_the_speaker_suggestions_is_used(world):
    calls = []

    def matcher(embedding, user_id, threshold=None, space_id=None):
        calls.append((user_id, threshold, space_id))
        return [{"speaker_id": 77, "name": "From the matcher", "similarity": 99.0},
                {"speaker_id": 78, "name": "Second", "similarity": 98.0}]

    with patch("src.services.speaker_embedding_matcher.find_matching_speakers", matcher):
        answer = identify(world, {"a": unit(2)})
    assert answer.get_json()["matches"] == {"a": {"speaker_id": 77, "name": "From the matcher"}}
    assert calls == [(world["owner"], voice_profiles.DEFAULT_SUGGESTION_THRESHOLD, world["space"])]


# ---------------------------------------------------------------- the scope

def test_a_full_access_token_does_not_include_the_voice_scope(world):
    answer = identify(world, {"a": unit(0)}, scopes=None)
    assert answer.status_code == 403
    body = answer.get_json()
    assert body["code"] == "insufficient_scope" and body["required_scopes"] == ["voice"]
    assert body["token_scopes"] == ["full"]
    assert "matches" not in body


@pytest.mark.parametrize("scopes", [
    ["read"],
    ["read", "write", "upload", "process", "share", "delete", "webhooks", "account"],
])
def test_a_scoped_token_without_voice_is_refused(world, scopes):
    answer = identify(world, {"a": unit(0)}, scopes=scopes)
    assert answer.status_code == 403 and answer.get_json()["code"] == "insufficient_scope"


def test_a_token_with_only_the_voice_scope_is_enough(world):
    assert identify(world, {"a": unit(0)}, scopes=["voice"]).status_code == 200


def test_a_browser_session_is_refused(world):
    with app.app_context():
        client = login_client(app, world["owner"], client_class=LoginClient)
        answer = client.post(URL, json={"embeddings": {"a": unit(0)}})
    assert answer.status_code == 403 and answer.get_json()["code"] == "voice_token_required"


def test_no_token_is_unauthorized(world):
    assert post(None, {"embeddings": {"a": unit(0)}}).status_code == 401


def test_the_voice_scope_does_not_open_other_routes(world):
    plain = world["token"](["voice"])
    with app.test_client() as client:
        answer = client.get("/api/v1/speakers", headers=_h(plain))
    assert answer.status_code == 403 and answer.get_json()["code"] == "insufficient_scope"


def test_an_sso_access_token_never_has_the_voice_scope(world, monkeypatch):
    from src.auth import sso_access_tokens as sso
    monkeypatch.setenv("SSO_API_SCOPES", "read voice")
    monkeypatch.setenv("SSO_API_CLIENT_SCOPES", "app=read voice")
    with app.app_context():
        assert sso.granted_scopes() == frozenset({"read"})
        assert sso.granted_scopes("app") == frozenset({"read"})
        assert sso.client_scopes() == {"app": frozenset({"read"})}
        user = db.session.get(User, world["owner"])
        # Even an SSO token object that claimed the scope is not accepted.
        claimed = sso.SSOAccessToken(user, "app", {"read", "voice"}, {"sub": "s"})
        assert voice_identify.token_has_scope(claimed) is False


# ------------------------------------------------- the two switches, off by default

def test_the_server_setting_is_off_by_default(monkeypatch):
    monkeypatch.delenv("ENABLE_VOICE_IDENTIFY", raising=False)
    with app.app_context():
        assert system_settings.setting("enable_voice_identify").default is False
        assert system_settings.get("enable_voice_identify") is False
        assert voice_identify.server_enabled() is False


def test_the_permission_is_off_for_a_new_account():
    with app.app_context():
        name = f"voice_{secrets.token_hex(4)}"
        user = User(username=name, email=f"{name}@local.test", password="x")
        db.session.add(user)
        db.session.commit()
        try:
            assert user.can_use_voice_identify is False
            assert voice_identify.user_allowed(user) is False
        finally:
            db.session.delete(user)
            db.session.commit()


def test_refused_while_the_server_setting_is_off(world, monkeypatch):
    plain = world["token"](["voice"])
    assert post(plain, {"embeddings": {"a": unit(0)}}).status_code == 200
    monkeypatch.setenv("ENABLE_VOICE_IDENTIFY", "false")
    answer = post(plain, {"embeddings": {"a": unit(0)}})
    assert answer.status_code == 403 and answer.get_json()["code"] == "voice_identify_disabled"
    assert "matches" not in answer.get_json()


def test_the_saved_server_setting_turns_it_on(world, monkeypatch):
    monkeypatch.delenv("ENABLE_VOICE_IDENTIFY", raising=False)
    plain = world["token"](["voice"])
    assert post(plain, {"embeddings": {"a": unit(0)}}).status_code == 403
    with app.app_context():
        system_settings.save("enable_voice_identify", "true")
    try:
        assert post(plain, {"embeddings": {"a": unit(0)}}).status_code == 200
    finally:
        with app.app_context():
            system_settings.save("enable_voice_identify", None)


def test_refused_without_the_permission_of_the_account(world):
    plain = world["token"](["voice"])
    with app.app_context():
        db.session.get(User, world["owner"]).can_use_voice_identify = False
        db.session.commit()
    answer = post(plain, {"embeddings": {"a": unit(0)}})
    assert answer.status_code == 403 and answer.get_json()["code"] == "voice_identify_not_permitted"
    # The other account still has it.
    assert identify(world, {"a": unit(5)}, role="other").status_code == 200


def test_an_administrator_sets_the_permission(world):
    with app.app_context():
        name = f"voiceadm_{secrets.token_hex(3)}"
        admin = User(username=name, email=f"{name}@local.test", password="x", is_admin=True)
        db.session.add(admin)
        db.session.get(User, world["owner"]).can_use_voice_identify = False
        db.session.commit()
        admin_id = admin.id
    try:
        with app.app_context():
            client = login_client(app, admin_id, client_class=LoginClient)
            answer = client.put(f"/admin/users/{world['owner']}", json={"can_use_voice_identify": True})
            assert answer.status_code == 200 and answer.get_json()["can_use_voice_identify"] is True
            assert db.session.get(User, world["owner"]).can_use_voice_identify is True
            listed = client.get("/admin/users?per_page=500").get_json()
            row = next(u for u in listed["users"] if u["id"] == world["owner"])
            assert row["can_use_voice_identify"] is True
            refused = client.put(f"/admin/users/{world['owner']}", json={"can_use_voice_identify": "yes"})
            assert refused.status_code == 400
    finally:
        with app.app_context():
            db.session.rollback()
            db.session.delete(db.session.get(User, admin_id))
            db.session.commit()


def test_capabilities_report_whether_the_account_can_identify_voices(world, monkeypatch):
    plain = world["token"](["read"])
    with app.test_client() as client:
        assert client.get("/api/v1/capabilities", headers=_h(plain)).get_json()["features"]["voice_identify"] is True
    monkeypatch.setenv("ENABLE_VOICE_IDENTIFY", "false")
    with app.test_client() as client:
        assert client.get("/api/v1/capabilities", headers=_h(plain)).get_json()["features"]["voice_identify"] is False


# ------------------------------------------------------- creating the token

def _create(world, body, role="owner", headers=None):
    with app.app_context():
        if headers:
            with app.test_client() as client:
                return client.post("/api/tokens", json=body, headers=headers)
        client = login_client(app, world[role], client_class=LoginClient)
        return client.post("/api/tokens", json=body)


def test_a_voice_token_is_created_in_account_settings_without_an_expiry(world):
    answer = _create(world, {"name": "recorder", "scopes": ["voice"], "expires_in_days": 0})
    assert answer.status_code == 201
    body = answer.get_json()
    assert body["scopes"] == ["voice"] and body["expires_at"] is None
    used = post(body["token"], {"embeddings": {"a": unit(0)}})
    assert used.status_code == 200 and used.get_json()["matches"]["a"]["name"] == "Alice"


def test_a_token_without_a_scope_list_is_full_access_without_voice(world):
    answer = _create(world, {"name": "full"})
    assert answer.status_code == 201 and answer.get_json()["scopes"] == ["full"]
    refused = post(answer.get_json()["token"], {"embeddings": {"a": unit(0)}})
    assert refused.status_code == 403 and refused.get_json()["code"] == "insufficient_scope"


def test_no_voice_token_while_the_server_setting_is_off(world, monkeypatch):
    monkeypatch.setenv("ENABLE_VOICE_IDENTIFY", "false")
    answer = _create(world, {"name": "t", "scopes": ["read", "voice"]})
    assert answer.status_code == 403 and answer.get_json()["code"] == "voice_identify_disabled"
    assert _create(world, {"name": "t", "scopes": ["read"]}).status_code == 201


def test_no_voice_token_without_the_permission(world):
    with app.app_context():
        db.session.get(User, world["owner"]).can_use_voice_identify = False
        db.session.commit()
    answer = _create(world, {"name": "t", "scopes": ["voice"]})
    assert answer.status_code == 403 and answer.get_json()["code"] == "voice_identify_not_permitted"
    with app.app_context():
        assert APIToken.query.filter_by(user_id=world["owner"]).count() == 0


def test_a_full_access_token_cannot_create_a_voice_token(world):
    full = world["token"](None)
    answer = _create(world, {"name": "t", "scopes": ["voice"]}, headers=_h(full))
    assert answer.status_code == 403 and answer.get_json()["code"] == "voice_scope_session_only"
    with app.app_context():
        assert APIToken.query.filter_by(user_id=world["owner"]).count() == 1
    # The same token may still create a token without the scope.
    assert _create(world, {"name": "t", "scopes": ["read"]}, headers=_h(full)).status_code == 201


@pytest.mark.parametrize("before,after,status", [
    (None, ["voice"], 400),                 # a full token gains nothing
    (None, ["read", "voice"], 400),
    (["read"], ["read", "voice"], 400),
    (["read", "voice"], ["voice"], 200),    # narrowing a token that has it
    (None, ["read"], 200),
])
def test_an_existing_token_cannot_be_given_the_voice_scope(world, before, after, status):
    plain = world["token"](before)
    token_id = world["token_ids"][plain]
    with app.app_context():
        client = login_client(app, world["owner"], client_class=LoginClient)
        answer = client.patch(f"/api/tokens/{token_id}", json={"scopes": after})
        assert answer.status_code == status
        stored = db.session.get(APIToken, token_id).scope_list
    assert stored == (sorted(after) if status == 200 else (["full"] if before is None else sorted(before)))


def test_the_token_list_shows_the_last_use(world):
    plain = world["token"](["voice"])
    token_id = world["token_ids"][plain]

    def listed():
        with app.app_context():
            client = login_client(app, world["owner"], client_class=LoginClient)
            return next(t for t in client.get("/api/tokens").get_json()["tokens"] if t["id"] == token_id)

    assert listed()["last_used_at"] is None
    assert post(plain, {"embeddings": {"a": unit(0)}}).status_code == 200
    assert listed()["last_used_at"] is not None


# ------------------------------------------------------------ the request body

def test_sixteen_embeddings_are_accepted_and_seventeen_refused(world):
    plain = world["token"](["voice"])
    sixteen = {f"k{i}": unit(i % DIM) for i in range(16)}
    answer = post(plain, {"embeddings": sixteen})
    assert answer.status_code == 200 and len(answer.get_json()["matches"]) == 16
    answer = post(plain, {"embeddings": {**sixteen, "k16": unit(0)}})
    assert answer.status_code == 400
    assert answer.get_json()["code"] == "voice_too_many_embeddings" and "16" in answer.get_json()["error"]


@pytest.mark.parametrize("body,code", [
    ({}, "voice_embeddings_required"),
    ({"embeddings": {}}, "voice_embeddings_required"),
    ({"embeddings": [unit(0)]}, "voice_embeddings_required"),
    ({"embeddings": "a"}, "voice_embeddings_required"),
    ({"embeddings": {"a": []}}, "voice_embedding_invalid"),
    ({"embeddings": {"a": "0.1,0.2"}}, "voice_embedding_invalid"),
    ({"embeddings": {"a": [1, 0, 0, 0, 0, 0, 0, "x"]}}, "voice_embedding_invalid"),
    ({"embeddings": {"a": [1, 0, 0, 0, 0, 0, 0, None]}}, "voice_embedding_invalid"),
    ({"embeddings": {"a": [True, False, False, False, False, False, False, False]}}, "voice_embedding_invalid"),
    ({"embeddings": {"a": [0.0] * DIM}}, "voice_embedding_invalid"),
    ({"embeddings": {"a": [[1.0] * DIM]}}, "voice_embedding_invalid"),
    ({"embeddings": {"a": [0.5] * 5000}}, "voice_embedding_invalid"),
    ({"embeddings": {"": unit(0)}}, "voice_embedding_invalid"),
    ({"embeddings": {"k" * 65: unit(0)}}, "voice_embedding_invalid"),
    ({"embeddings": {"a": unit(0)}, "dimension": "8"}, "field_out_of_range"),
    ({"embeddings": {"a": unit(0)}, "dimension": 0}, "field_out_of_range"),
    ({"embeddings": {"a": unit(0)}, "space_id": 1.5}, "field_out_of_range"),
    ({"embeddings": {"a": unit(0)}, "space_id": True}, "field_out_of_range"),
])
def test_malformed_input_is_a_400_in_the_api_error_shape(world, body, code):
    answer = post(world["token"](["voice"]), body)
    assert answer.status_code == 400, answer.get_json()
    data = answer.get_json()
    assert data["code"] == code and isinstance(data["error"], str) and data["error"]
    assert "matches" not in data


@pytest.mark.parametrize("raw,content_type,status,code", [
    (b"", "application/json", 400, "no_data_provided"),
    (b"{not json", "application/json", 400, "invalid_json"),
    (b"[1, 2]", "application/json", 400, "body_must_be_object"),
    (b'{"embeddings": {"a": [NaN, 1, 0, 0, 0, 0, 0, 0]}}', "application/json", 400, "voice_embedding_invalid"),
    (b'{"embeddings": {"a": [Infinity, 1, 0, 0, 0, 0, 0, 0]}}', "application/json", 400, "voice_embedding_invalid"),
    (b'{"embeddings": {"a": [1]}}', "text/plain", 415, "invalid_json"),
])
def test_a_body_that_is_not_a_json_object_is_refused(world, raw, content_type, status, code):
    with app.test_client() as client:
        answer = client.post(URL, data=raw, content_type=content_type, headers=_h(world["token"](["voice"])))
    assert answer.status_code == status and answer.get_json()["code"] == code


# ------------------------------------------------------------------ the space

def test_an_embedding_of_another_dimension_is_a_409(world):
    answer = identify(world, {"a": unit(0, dim=DIM + 4)})
    assert answer.status_code == 409
    assert answer.get_json()["code"] == "voice_space_mismatch" and "matches" not in answer.get_json()


def test_embeddings_of_two_dimensions_in_one_request_are_a_409(world):
    answer = identify(world, {"a": unit(0), "b": unit(0, dim=DIM + 1)})
    assert answer.status_code == 409 and answer.get_json()["code"] == "voice_space_mismatch"


@pytest.mark.parametrize("extra,status", [
    ({"dimension": DIM}, 200),
    ({"dimension": DIM + 1}, 409),
    ({"dimension": 192}, 409),
])
def test_the_dimension_the_client_states_must_be_the_one_of_the_space(world, extra, status):
    answer = identify(world, {"a": unit(0)}, **extra)
    assert answer.status_code == status
    if status == 409:
        assert answer.get_json()["code"] == "voice_space_mismatch"


def test_the_space_the_client_names_must_be_the_one_in_use(world):
    assert identify(world, {"a": unit(0)}, space_id=world["space"]).status_code == 200
    answer = identify(world, {"a": unit(0)}, space_id=world["space"] + 1000)
    assert answer.status_code == 409 and answer.get_json()["code"] == "voice_space_mismatch"


def test_nothing_is_compared_when_the_space_does_not_match(world):
    def matcher(*args, **kwargs):
        raise AssertionError("compared")

    with patch("src.services.speaker_embedding_matcher.find_matching_speakers", matcher):
        assert identify(world, {"a": unit(0, dim=4)}).status_code == 409


def test_without_a_registered_space_the_dimensions_of_the_profiles_decide(world):
    """The backend was never probed: no current and no legacy space."""
    with app.app_context():
        SpeakerVoiceSample.query.filter(SpeakerVoiceSample.user_id.in_([world["owner"], world["other"]])) \
            .update({"space_id": None}, synchronize_session=False)
        db.session.commit()
    with patch.object(voice_profiles, "current_space_id", lambda: None), \
         patch.object(voice_profiles, "legacy_space_id", lambda: None):
        ok = identify(world, {"a": unit(0)})
        wrong = identify(world, {"a": unit(0, dim=DIM * 2)})
    assert ok.status_code == 200
    assert ok.get_json()["space_id"] is None and ok.get_json()["matches"]["a"]["name"] == "Alice"
    assert wrong.status_code == 409 and wrong.get_json()["code"] == "voice_space_mismatch"


# -------------------------------------------------------------- the transport

REMOTE = {"REMOTE_ADDR": "203.0.113.9"}


def test_plain_http_from_another_machine_is_refused(world):
    plain = world["token"](["voice"])
    answer = post(plain, {"embeddings": {"a": unit(0)}}, environ_base=REMOTE)
    assert answer.status_code == 403 and answer.get_json()["code"] == "voice_https_required"
    assert "matches" not in answer.get_json()


@pytest.mark.parametrize("address", ["192.168.1.20", "10.0.0.5", "169.254.3.3", "::ffff:203.0.113.9", "not-an-address"])
def test_a_lan_address_is_not_a_local_address(world, address):
    answer = post(world["token"](["voice"]), {"embeddings": {"a": unit(0)}}, environ_base={"REMOTE_ADDR": address})
    assert answer.status_code == 403 and answer.get_json()["code"] == "voice_https_required"


@pytest.mark.parametrize("address", ["127.0.0.1", "127.8.9.1", "::1", "::ffff:127.0.0.1"])
def test_plain_http_from_the_server_itself_is_accepted(world, address):
    answer = post(world["token"](["voice"]), {"embeddings": {"a": unit(0)}}, environ_base={"REMOTE_ADDR": address})
    assert answer.status_code == 200


def test_https_from_another_machine_is_accepted(world):
    answer = post(world["token"](["voice"]), {"embeddings": {"a": unit(0)}},
                  environ_base=REMOTE, base_url="https://speakr.test")
    assert answer.status_code == 200


def _proxied(world, headers, monkeypatch, trusted):
    """A request from a reverse proxy on the server itself."""
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")
    monkeypatch.setenv("TRUSTED_PROXIES", "127.0.0.1" if trusted else "10.9.9.9")
    plain = world["token"](["voice"])
    with app.test_client() as client:
        return client.post(URL, json={"embeddings": {"a": unit(0)}}, headers={**_h(plain), **headers},
                           environ_base={"REMOTE_ADDR": "127.0.0.1"})


def test_behind_a_trusted_proxy_the_forwarded_scheme_and_address_count(world, monkeypatch):
    https = _proxied(world, {"X-Forwarded-For": "203.0.113.9", "X-Forwarded-Proto": "https"}, monkeypatch, True)
    assert https.status_code == 200
    http = _proxied(world, {"X-Forwarded-For": "203.0.113.9", "X-Forwarded-Proto": "http"}, monkeypatch, True)
    assert http.status_code == 403 and http.get_json()["code"] == "voice_https_required"


@pytest.mark.parametrize("headers", [
    {"X-Forwarded-For": "203.0.113.9"},
    {"X-Forwarded-For": "203.0.113.9", "X-Forwarded-Proto": "https"},
    {"Forwarded": "for=203.0.113.9;proto=https"},
    {"X-Real-IP": "203.0.113.9"},
])
def test_forwarding_headers_that_are_not_trusted_do_not_make_a_request_local_or_secure(world, monkeypatch, headers):
    answer = _proxied(world, headers, monkeypatch, False)
    assert answer.status_code == 403 and answer.get_json()["code"] == "voice_https_required"


# ---------------------------------------------------------------- rate limit

@pytest.fixture
def live_limiter():
    """An enabled limiter in place of the suite's disabled one: 2 voice
    requests per minute for a token, 100 for the account."""
    from flask import Flask
    from flask_limiter import Limiter
    from flask_limiter.util import get_remote_address
    import src.app as app_module
    from src.api import api_v1
    from src.utils import token_auth
    live = Limiter(get_remote_address, storage_uri="memory://", enabled=True)
    live.init_app(Flask("limiter-host"))
    with patch.object(app_module, "limiter", live), patch.object(api_v1, "limiter", live), \
         patch.dict(token_auth._RATE_LIMITS, {"voice": "2 per minute"}), \
         patch.dict(token_auth._USER_RATE_LIMITS, {"voice": "100 per minute"}):
        yield live


def test_each_token_has_its_own_voice_budget(world, live_limiter):
    first, second, other = world["token"](["voice"]), world["token"](["voice"]), world["token"](["voice"], "other")
    body = {"embeddings": {"a": unit(0)}}
    with app.app_context():
        client = LoginClient(app, app.response_class)
        codes = [client.post(URL, json=body, headers=_h(first)).status_code for _ in range(3)]
        refused = client.post(URL, json=body, headers=_h(first))
        others = [client.post(URL, json=body, headers=_h(plain)).status_code for plain in (second, other)]
    assert codes == [200, 200, 429]
    assert refused.status_code == 429 and refused.headers.get("Retry-After")
    assert refused.get_json()["code"] == "token_rate_limit_exceeded" and "matches" not in refused.get_json()
    assert others == [200, 200]


def test_the_voice_budget_is_its_own_kind_with_a_default():
    from src.utils import token_auth
    view = app.view_functions["api_v1.identify_voices"]
    assert view._required_scopes == frozenset({"voice"})
    assert token_auth._rate_category({"voice"}) == "voice"
    if not os.environ.get("API_TOKEN_RATE_LIMIT_VOICE"):
        assert token_auth._RATE_LIMITS["voice"] == "20 per minute"
    if not os.environ.get("API_USER_RATE_LIMIT_VOICE"):
        assert token_auth._USER_RATE_LIMITS["voice"] == token_auth._doubled(token_auth._RATE_LIMITS["voice"])


# ------------------------------------------------- nothing stored, nothing logged

MARKER = 0.123456789


def _marked():
    vector = unit(0)
    vector[3] = MARKER
    return vector


def _stored_state(world):
    with app.app_context():
        db.session.rollback()
        samples = [(s.id, s.speaker_id, bytes(s.embedding), s.space_id, s.weight)
                   for s in SpeakerVoiceSample.query.order_by(SpeakerVoiceSample.id).all()]
        speakers = [(s.id, s.name, s.average_embedding, s.embedding_count, json.dumps(s.embeddings_history))
                    for s in Speaker.query.order_by(Speaker.id).all()]
        spaces = [(s.id, s.dimension, json.dumps(s.canary_embedding))
                  for s in VoiceEmbeddingSpace.query.order_by(VoiceEmbeddingSpace.id).all()]
    return samples, speakers, spaces


def test_submitted_embeddings_are_not_stored(world):
    before = _stored_state(world)
    answer = identify(world, {"a": _marked(), "b": unit(1), "c": unit(4)})
    assert answer.status_code == 200 and answer.get_json()["matches"]["a"]["name"] == "Alice"
    assert _stored_state(world) == before


@pytest.mark.parametrize("body,status", [
    ({"embeddings": {"secretkey": _marked()}}, 200),
    ({"embeddings": {"secretkey": _marked() + [MARKER]}}, 409),
    ({"embeddings": {"secretkey": _marked() + ["x"]}}, 400),
    ({"embeddings": {"secretkey": _marked()}, "dimension": 3}, 409),
])
def test_submitted_embeddings_are_not_logged_or_put_in_an_answer_or_the_audit_log(world, caplog, body, status):
    plain = world["token"](["voice"])
    with app.app_context():
        start = max_id()
    with caplog.at_level(logging.DEBUG):
        answer = post(plain, body)
    assert answer.status_code == status
    with app.app_context():
        rows = rows_after(start)
        audit_text = " ".join(json.dumps(row.details) for row in rows)
    logged = caplog.text + " ".join(str(record.args) for record in caplog.records)
    for text in (logged, audit_text):
        assert "123456" not in text and "secretkey" not in text
    if status != 200:
        assert "123456" not in answer.get_data(as_text=True)
        assert "secretkey" not in answer.get_data(as_text=True)


# ---------------------------------------------------------------- audit event

def test_one_audit_event_per_request_with_the_token_and_the_count(world):
    plain = world["token"](["voice"])
    token_id = world["token_ids"][plain]
    with app.app_context():
        start = max_id()
    assert post(plain, {"embeddings": {"a": unit(0), "b": unit(1), "c": unit(4)}}).status_code == 200
    assert post(plain, {"embeddings": {"a": unit(0)}}).status_code == 200
    with app.app_context():
        rows = rows_after(start, event="voice.identified")
        assert [(r.details, r.actor_kind, r.actor_token_id, r.actor_user_id, r.outcome, r.event_group) for r in rows] == [
            ({"token_id": token_id, "count": 3}, "api_token", token_id, world["owner"], "success", "access"),
            ({"token_id": token_id, "count": 1}, "api_token", token_id, world["owner"], "success", "access"),
        ]


def test_a_request_refused_for_its_space_is_recorded_as_failed(world):
    plain = world["token"](["voice"])
    with app.app_context():
        start = max_id()
    assert post(plain, {"embeddings": {"a": unit(0, dim=3), "b": unit(1, dim=3)}}).status_code == 409
    with app.app_context():
        [row] = rows_after(start, event="voice.identified")
        assert row.outcome == "failed" and row.details == {"token_id": world["token_ids"][plain], "count": 2}


@pytest.mark.parametrize("case", ["full_token", "setting_off", "no_permission", "malformed", "http"])
def test_a_request_that_reads_no_embedding_leaves_no_voice_event(world, monkeypatch, case):
    plain = world["token"](None if case == "full_token" else ["voice"])
    body, kwargs = {"embeddings": {"a": unit(0)}}, {}
    if case == "setting_off":
        monkeypatch.setenv("ENABLE_VOICE_IDENTIFY", "false")
    elif case == "no_permission":
        with app.app_context():
            db.session.get(User, world["owner"]).can_use_voice_identify = False
            db.session.commit()
    elif case == "malformed":
        body = {"embeddings": {"a": "x"}}
    elif case == "http":
        kwargs = {"environ_base": REMOTE}
    with app.app_context():
        start = max_id()
    assert post(plain, body, **kwargs).status_code in (400, 403)
    with app.app_context():
        assert rows_after(start, event="voice.identified") == []


# ---------------------------------------------------- no route returns a profile

def test_no_api_answer_about_a_speaker_holds_an_embedding(world):
    """The profile of Alice is the unit vector of axis 0; its values and its
    bytes are in no answer of the speaker routes."""
    full = world["token"](None)
    with app.app_context():
        client = login_client(app, world["owner"], client_class=LoginClient)
        answers = [client.get("/speakers"), client.get(f"/speakers/{world['Alice']}/voice_samples")]
    with app.test_client() as client:
        answers.append(client.get("/api/v1/speakers", headers=_h(full)))
    for answer in answers:
        assert answer.status_code == 200
        text = answer.get_data(as_text=True)
        assert '"embedding"' not in text and "average_embedding" not in text and "canary" not in text
        assert "[1.0, 0.0" not in text and "[1, 0" not in text


def test_the_openapi_document_describes_the_route(world):
    plain = world["token"](["read"])
    with app.test_client() as client:
        limited = client.get("/api/v1/openapi.json", headers=_h(plain)).get_json()
        full = client.get("/api/v1/openapi.json", headers=_h(world["token"](None))).get_json()
    assert "/speakers/identify" not in limited["paths"]
    operation = full["paths"]["/speakers/identify"]["post"]
    assert operation["x-required-scopes"] == ["voice"]
    assert operation["requestBody"]["content"]["application/json"]["schema"]["properties"]["embeddings"]["maxProperties"] \
        == voice_identify.MAX_EMBEDDINGS
    assert set(operation["responses"]) >= {"200", "400", "403", "409", "429"}


# ------------------------------------------------------------ the account page

def _account_page(world):
    with app.app_context():
        client = login_client(app, world["owner"], client_class=LoginClient)
        answer = client.get("/account")
    assert answer.status_code == 200
    return answer.get_data(as_text=True)


def test_the_token_form_offers_the_voice_scope_only_while_both_switches_are_on(world, monkeypatch):
    box = 'class="token-scope-box mt-0.5" value="voice"'
    assert box in _account_page(world)
    monkeypatch.setenv("ENABLE_VOICE_IDENTIFY", "false")
    assert box not in _account_page(world)
    monkeypatch.setenv("ENABLE_VOICE_IDENTIFY", "true")
    with app.app_context():
        db.session.get(User, world["owner"]).can_use_voice_identify = False
        db.session.commit()
    assert box not in _account_page(world)


def test_no_preset_of_the_token_form_includes_the_voice_scope(world):
    import re
    page = _account_page(world)
    select = page[page.index('<select id="tokenScopePreset"'):]
    select = select[:select.index("</select>")]
    values = re.findall(r'<option value="([^"]*)"', select)
    assert "full" in values and "custom" in values
    assert not any("voice" in value.split(",") for value in values)


# ------------------------------------------------------------------ the upgrade

def _upgrade_fixtures():
    from tests.test_upgrade_mailr_api import FIXTURES
    return FIXTURES


@pytest.mark.parametrize("fixture", _upgrade_fixtures(), ids=[f[:-4] for f in _upgrade_fixtures()])
def test_an_upgrade_gives_no_account_and_no_token_the_voice_permission(tmp_path, fixture):
    import sqlite3
    from tests.test_upgrade_mailr_api import _columns, _load, _upgrade
    db_path, con = _load(tmp_path, fixture)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.execute('INSERT INTO "user" (id, username, email, password) VALUES (1, ?, ?, ?)',
                ("u", "u@example.test", "hash"))
    if "api_token" in tables:
        con.execute("INSERT INTO api_token (id, user_id, token_hash, name, created_at, revoked) "
                    "VALUES (6, 1, 'def456', 'cli', '2026-03-01 00:00:00', 0)")
    con.commit()
    con.close()

    _upgrade(db_path)
    _upgrade(db_path)   # second start: no-op, no error

    con = sqlite3.connect(db_path)
    assert "can_use_voice_identify" in _columns(con, "user")
    assert con.execute('SELECT can_use_voice_identify FROM "user" WHERE id = 1').fetchone()[0] in (0, None)
    if "api_token" in tables:
        # Still a full-access token: no scope list, so no voice scope.
        assert con.execute("SELECT scopes FROM api_token WHERE id = 6").fetchone()[0] is None
    saved = con.execute("SELECT value FROM system_setting WHERE key = 'enable_voice_identify'").fetchone()
    con.close()
    assert saved is None or saved[0] in (None, "")
