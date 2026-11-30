"""Authorization / IDOR regression tests for src/api/shares.py.

This is the highest-risk private-data-leak surface in the app (public links +
internal user-to-user sharing) and previously had ZERO test coverage. These
tests assert the EXACT observed behaviour of the routes (status codes + body),
focused on the negative / cross-user (IDOR) boundaries.

Two harness details matter a great deal here:

1. Flask-Login caches the resolved ``current_user`` on the application context.
   If client requests are issued INSIDE an enclosing ``with app.app_context():``
   block, the first request's user is cached and every later request in that
   same context resolves to the SAME user regardless of which session cookie the
   test client sends. That silently makes a "recipient" client act as the
   "owner". To avoid it, all DB work happens inside a short-lived ``_db()``
   context manager (which exits before any HTTP call) and every ``client.*``
   request is issued with NO app context active, so each request pushes its own.

2. ``src/api/shares.py`` and ``src/app.py`` each read ENABLE_PUBLIC_SHARING /
   ENABLE_INTERNAL_SHARING into module-level booleans AT IMPORT TIME (from the
   project .env via load_dotenv). The exact ambient value differs by machine/CI,
   so the tests force the flags to a known value via context managers that patch
   the module globals in BOTH modules (has_recording_access in src.app gates on
   its own copy of ENABLE_INTERNAL_SHARING).

``create_share`` requires request.is_secure, so the secure-path tests issue the
request with wsgi.url_scheme=https via environ_overrides.

Run:
    HOME=/tmp /tmp/speakr_testvenv/bin/python -m pytest \
        tests/test_shares_authz.py -p no:cacheprovider -q
"""

import os
import sys
import tempfile
import uuid
from contextlib import contextmanager
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# When run standalone (python tests/test_shares_authz.py), conftest.py is NOT
# loaded, so point the app at a throwaway DB / upload dir before importing it.
# Under pytest, conftest.py has already set these and setdefault is a no-op.
if "SQLALCHEMY_DATABASE_URI" not in os.environ:
    _STANDALONE_DIR = tempfile.mkdtemp(prefix="speakr_shares_authz_")
    os.environ["SQLALCHEMY_DATABASE_URI"] = (
        f"sqlite:///{os.path.join(_STANDALONE_DIR, 'test.db')}"
    )
    os.environ.setdefault("UPLOAD_FOLDER", os.path.join(_STANDALONE_DIR, "uploads"))
    os.environ.setdefault("SECRET_KEY", "pytest-secret-key")
    os.environ.setdefault("ENABLE_AUTO_PROCESSING", "false")
    os.environ.setdefault("TEXT_MODEL_API_KEY", "test-key")

import src.app as app_module
import src.api.shares as shares_module
from src.app import app, db
from src.models import User, Recording, Share, InternalShare, SharedRecordingState

app.config["WTF_CSRF_ENABLED"] = False

HTTPS = {"wsgi.url_scheme": "https"}


@pytest.fixture
def search_level_everyone():
    """The user search level everyone, at which a share may name any account
    by its id alone. The other levels are covered in
    tests/test_share_recipient_scope.py."""
    from src.models import SystemSetting
    with app.app_context():
        row = SystemSetting.query.filter_by(key='user_search_scope').first()
        saved = None if row is None else (row.value, row.setting_type)
        SystemSetting.set_setting('user_search_scope', 'everyone', None, 'string')
    yield
    with app.app_context():
        if saved is None:
            db.session.delete(SystemSetting.query.filter_by(key='user_search_scope').first())
            db.session.commit()
        else:
            SystemSetting.set_setting('user_search_scope', saved[0], None, saved[1])


# --- DB / context helpers ---------------------------------------------------

@contextmanager
def _db():
    """Short-lived app context for DB work only.

    Must be exited before issuing client requests so Flask-Login does not cache
    a stale current_user across differently-authenticated requests.
    """
    with app.app_context():
        yield


def _setup_user(prefix, can_share_publicly=True):
    """Create a user and return its id (a plain int, safe to use after the
    context closes)."""
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"{prefix[:11]}_{suffix}",
        email=f"{prefix}_{suffix}@local.test",
        password="x",
        can_share_publicly=can_share_publicly,
    )
    db.session.add(user)
    db.session.commit()
    return user.id


def _make_recording(user_id, title="r"):
    rec = Recording(
        user_id=user_id,
        title=title,
        audio_path="/tmp/x.mp3",
        status="COMPLETED",
    )
    db.session.add(rec)
    db.session.commit()
    return rec.id


def _make_public_share(recording_id, user_id):
    share = Share(recording_id=recording_id, user_id=user_id)
    db.session.add(share)
    db.session.commit()
    return share.public_id, share.id


def _make_internal_share(recording_id, owner_id, recipient_id,
                         can_edit=False, can_reshare=False):
    share = InternalShare(
        recording_id=recording_id,
        owner_id=owner_id,
        shared_with_user_id=recipient_id,
        can_edit=can_edit,
        can_reshare=can_reshare,
    )
    db.session.add(share)
    db.session.commit()
    return share.id


def _client_for(user_id):
    """Build a fresh test client with the session pre-authenticated as user_id.

    Returned with NO app context active; the caller must issue requests while no
    app context is on the stack (see module docstring).
    """
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["_user_id"] = str(user_id)
        sess["_fresh"] = True
    return client


def _anon_client():
    return app.test_client()


# --- config-flag forcing ----------------------------------------------------

@contextmanager
def _flag(module_attr, value, *modules):
    """Temporarily set a module-level config bool on each given module."""
    # A name read through the module __getattr__ (apply_hot_settings) is not
    # in the module __dict__. It is removed again afterwards: put back with
    # setattr, it would stay an ordinary attribute and the saved setting would
    # be ignored by every later test in the process.
    missing = object()
    saved = [(m, m.__dict__.get(module_attr, missing)) for m in modules]
    for m in modules:
        setattr(m, module_attr, value)
    try:
        yield
    finally:
        for m, old in saved:
            if old is missing:
                m.__dict__.pop(module_attr, None)
            else:
                setattr(m, module_attr, old)


def _internal_enabled():
    return _flag("ENABLE_INTERNAL_SHARING", True, app_module, shares_module)


def _internal_disabled():
    return _flag("ENABLE_INTERNAL_SHARING", False, app_module, shares_module)


def _public_enabled():
    # The routes read the switch through public_sharing_enabled(), the reader
    # API v1 and the public link pages use (#685)
    return patch.object(shares_module, "public_sharing_enabled", return_value=True)


def _public_disabled():
    return patch.object(shares_module, "public_sharing_enabled", return_value=False)


# --- cleanup ----------------------------------------------------------------

def _cleanup_ids(user_ids=(), recording_ids=()):
    with _db():
        for rid in recording_ids:
            Share.query.filter_by(recording_id=rid).delete()
            InternalShare.query.filter_by(recording_id=rid).delete()
            SharedRecordingState.query.filter_by(recording_id=rid).delete()
            rec = db.session.get(Recording, rid)
            if rec is not None:
                db.session.delete(rec)
        for uid in user_ids:
            u = db.session.get(User, uid)
            if u is not None:
                db.session.delete(u)
        db.session.commit()


# =============================================================================
# Public share link: anonymous view
# =============================================================================

def test_public_view_valid_public_id_returns_recording():
    """A valid public_id renders the shared recording to an anonymous viewer."""
    with _db():
        owner = _setup_user("pv_owner")
        rec = _make_recording(owner, "secret meeting")
        public_id, _ = _make_public_share(rec, owner)

    resp = _anon_client().get(f"/share/{public_id}")
    assert resp.status_code == 200
    assert b"secret meeting" in resp.data

    _cleanup_ids([owner], [rec])


def test_public_view_nonexistent_public_id_returns_404():
    """An unknown public_id must 404 — never leak that recordings exist."""
    resp = _anon_client().get("/share/this-id-does-not-exist-xyz")
    assert resp.status_code == 404


def test_public_view_revoked_public_id_returns_404():
    """After the share row is deleted (revoked) the link 404s and leaks nothing."""
    with _db():
        owner = _setup_user("pv_revoked")
        rec = _make_recording(owner, "revoked content")
        public_id, share_id = _make_public_share(rec, owner)
        db.session.delete(db.session.get(Share, share_id))
        db.session.commit()

    resp = _anon_client().get(f"/share/{public_id}")
    assert resp.status_code == 404
    assert b"revoked content" not in resp.data

    _cleanup_ids([owner], [rec])


# =============================================================================
# Public shared-audio endpoint
# =============================================================================

def test_shared_audio_nonexistent_public_id_returns_404():
    """An unknown public_id on the audio endpoint must be a 404, not a 500.

    get_shared_audio() now re-raises HTTPException so first_or_404()'s 404
    propagates instead of being masked as a generic 500 by the broad
    ``except Exception``. No audio is served either way; this asserts the
    correct status (matches the sibling HTML view /share/<public_id>).
    """
    resp = _anon_client().get("/share/audio/nope-not-a-real-id")
    assert resp.status_code == 404


def test_shared_audio_valid_share_missing_file_returns_404():
    """A valid share whose audio file is absent on disk returns 404 (not 200).

    The recording.audio_path ('/tmp/x.mp3') does not exist, so the route hits the
    os.path.exists branch -> 'Audio file missing from server'. Proves the
    endpoint resolves the share but never serves a phantom/other file.
    """
    with _db():
        owner = _setup_user("audio_owner")
        rec = _make_recording(owner, "with audio")
        public_id, _ = _make_public_share(rec, owner)

    resp = _anon_client().get(f"/share/audio/{public_id}")
    assert resp.status_code == 404
    assert b"missing from server" in resp.data

    _cleanup_ids([owner], [rec])


# =============================================================================
# Create public share link: ownership boundary
# =============================================================================

def test_create_share_by_owner_succeeds():
    """The owner can create a public share link for their own recording over HTTPS."""
    with _db():
        owner = _setup_user("cs_owner")
        rec = _make_recording(owner, "mine to share")

    with _public_enabled():
        resp = _client_for(owner).post(
            f"/api/recording/{rec}/share",
            json={"share_summary": True, "share_notes": True},
            environ_overrides=HTTPS,
        )
    assert resp.status_code == 201, resp.data
    body = resp.get_json()
    assert body["success"] is True
    assert "share_url" in body

    with _db():
        assert Share.query.filter_by(recording_id=rec).count() == 1
    _cleanup_ids([owner], [rec])


def test_cookie_share_url_uses_app_base_url():
    """#498: the web route builds the link from APP_BASE_URL, not X-Forwarded-Host."""
    from unittest.mock import patch
    with _db():
        owner = _setup_user("cs_base")
        rec = _make_recording(owner, "base url")

    with _public_enabled(), patch.dict(os.environ, {"APP_BASE_URL": "https://speakr.example.com"}):
        client = _client_for(owner)
        resp = client.post(
            f"/api/recording/{rec}/share", json={},
            headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "attacker.example"},
        )
        again = client.get(f"/api/recording/{rec}/share",
                           headers={"X-Forwarded-Host": "other.example"})
    assert resp.status_code == 201, resp.data
    assert resp.get_json()["share_url"].startswith("https://speakr.example.com/share/")
    assert again.get_json()["share_url"].startswith("https://speakr.example.com/share/")
    _cleanup_ids([owner], [rec])


def test_create_share_for_other_users_recording_is_denied():
    """IDOR: a non-owner cannot create a public link for someone else's recording.

    The route returns 404 ('Recording not found or you do not have permission')
    and NO Share row is created for the victim's recording.
    """
    with _db():
        victim = _setup_user("cs_victim")
        attacker = _setup_user("cs_attacker")
        victim_rec = _make_recording(victim, "victims private rec")

    with _public_enabled():
        resp = _client_for(attacker).post(
            f"/api/recording/{victim_rec}/share", json={}, environ_overrides=HTTPS,
        )
    assert resp.status_code == 404, resp.data
    with _db():
        assert Share.query.filter_by(recording_id=victim_rec).count() == 0, (
            "IDOR: attacker created a public share link for the victim's recording"
        )
    _cleanup_ids([victim, attacker], [victim_rec])


def test_create_share_refused_when_public_sharing_disabled():
    """With ENABLE_PUBLIC_SHARING off, even the owner is refused (403)."""
    with _db():
        owner = _setup_user("cs_disabled")
        rec = _make_recording(owner)

    with _public_disabled():
        resp = _client_for(owner).post(
            f"/api/recording/{rec}/share", json={}, environ_overrides=HTTPS,
        )
    assert resp.status_code == 403, resp.data
    with _db():
        assert Share.query.filter_by(recording_id=rec).count() == 0
    _cleanup_ids([owner], [rec])


def test_create_share_refused_when_user_lacks_permission():
    """A user with can_share_publicly=False is refused (403)."""
    with _db():
        owner = _setup_user("cs_noperm", can_share_publicly=False)
        rec = _make_recording(owner)

    with _public_enabled():
        resp = _client_for(owner).post(
            f"/api/recording/{rec}/share", json={}, environ_overrides=HTTPS,
        )
    assert resp.status_code == 403, resp.data
    with _db():
        assert Share.query.filter_by(recording_id=rec).count() == 0
    _cleanup_ids([owner], [rec])


def test_create_share_refused_over_insecure_connection():
    """Creating a share over plain HTTP (not is_secure) is refused (403)."""
    with _db():
        owner = _setup_user("cs_http")
        rec = _make_recording(owner)

    with _public_enabled():
        resp = _client_for(owner).post(f"/api/recording/{rec}/share", json={})
    assert resp.status_code == 403, resp.data
    with _db():
        assert Share.query.filter_by(recording_id=rec).count() == 0
    _cleanup_ids([owner], [rec])


def test_create_share_requires_login():
    """Anonymous create-share bounces to login (302/401)."""
    with _db():
        owner = _setup_user("cs_anon")
        rec = _make_recording(owner)

    resp = _anon_client().post(
        f"/api/recording/{rec}/share", json={}, environ_overrides=HTTPS,
    )
    assert resp.status_code in (302, 401), resp.status_code
    _cleanup_ids([owner], [rec])


# =============================================================================
# get_existing_share ownership boundary
# =============================================================================

def test_get_existing_share_other_users_recording_returns_404():
    """IDOR: GET share-status for another user's recording must 404, even if a
    share exists, so existence/metadata never leaks."""
    with _db():
        victim = _setup_user("ges_victim")
        attacker = _setup_user("ges_attacker")
        rec = _make_recording(victim)
        _make_public_share(rec, victim)

    resp = _client_for(attacker).get(f"/api/recording/{rec}/share")
    assert resp.status_code == 404, resp.data
    _cleanup_ids([victim, attacker], [rec])


# =============================================================================
# Manage public shares: /api/shares, PUT/DELETE /api/share/<id>
# =============================================================================

def test_get_shares_returns_only_own_shares():
    """GET /api/shares returns ONLY the caller's shares, not other users'."""
    with _db():
        a = _setup_user("ls_a")
        b = _setup_user("ls_b")
        rec_a = _make_recording(a)
        rec_b = _make_recording(b)
        _, share_a_id = _make_public_share(rec_a, a)
        _, share_b_id = _make_public_share(rec_b, b)

    resp = _client_for(a).get("/api/shares")
    assert resp.status_code == 200
    ids = {s["id"] for s in resp.get_json()}
    assert share_a_id in ids
    assert share_b_id not in ids, "GET /api/shares leaked another user's share"
    _cleanup_ids([a, b], [rec_a, rec_b])


def test_update_other_users_share_returns_404():
    """IDOR: PUT on a share you don't own must 404 and not mutate it."""
    with _db():
        victim = _setup_user("us_victim")
        attacker = _setup_user("us_attacker")
        rec = _make_recording(victim)
        _, share_id = _make_public_share(rec, victim)

    resp = _client_for(attacker).put(
        f"/api/share/{share_id}", json={"share_summary": False},
    )
    assert resp.status_code == 404, resp.data
    with _db():
        share = db.session.get(Share, share_id)
        assert share.share_summary is True, "IDOR: attacker mutated victim's share"
    _cleanup_ids([victim, attacker], [rec])


def test_delete_other_users_share_returns_404_and_survives():
    """IDOR: DELETE on a share you don't own must 404 and the share survives."""
    with _db():
        victim = _setup_user("ds_victim")
        attacker = _setup_user("ds_attacker")
        rec = _make_recording(victim)
        _, share_id = _make_public_share(rec, victim)

    resp = _client_for(attacker).delete(f"/api/share/{share_id}")
    assert resp.status_code == 404, resp.data
    with _db():
        assert db.session.get(Share, share_id) is not None, (
            "IDOR: attacker deleted victim's public share"
        )
    _cleanup_ids([victim, attacker], [rec])


# =============================================================================
# users/search + can-share-publicly auth gating
# =============================================================================

def test_users_search_requires_login():
    resp = _anon_client().get("/api/users/search?q=alice")
    assert resp.status_code in (302, 401), resp.status_code


def test_users_search_403_when_internal_sharing_disabled():
    """With internal sharing off, user search is refused even for a logged-in
    user — prevents user enumeration when the feature is off."""
    with _db():
        user = _setup_user("srch_off")
    with _internal_disabled():
        resp = _client_for(user).get("/api/users/search?q=ab")
    assert resp.status_code == 403, resp.data
    _cleanup_ids([user], [])


def test_users_search_matches_underscore_literally():
    """#485: in a search by part of a username, '_' and '%' are literal."""
    tok = uuid.uuid4().hex[:8]
    with _db():
        searcher = _setup_user("srch_lit")
        ids = []
        for name in (f"{tok}_a_b", f"{tok}_aXb", f"{tok}_50%", f"{tok}_500"):
            u = User(username=name, email=f"{name.replace('%', 'p')}@local.test", password="x")
            db.session.add(u)
            db.session.commit()
            ids.append(u.id)
    try:
        with _internal_enabled(), _usernames_shown():
            client = _client_for(searcher)
            names = lambda q: {u["username"] for u in
                               client.get("/api/users/search", query_string={"q": q}).get_json()}
            assert names(f"{tok}_a_b") == {f"{tok}_a_b"}
            assert names(f"{tok}_50%") == {f"{tok}_50%"}
    finally:
        _cleanup_ids([searcher, *ids], [])


def test_can_share_publicly_requires_login():
    resp = _anon_client().get("/api/permissions/can-share-publicly")
    assert resp.status_code in (302, 401), resp.status_code


def test_can_share_publicly_reflects_user_permission():
    """The endpoint reports the AND of user.can_share_publicly and the global
    ENABLE_PUBLIC_SHARING flag (forced True here)."""
    with _db():
        allowed = _setup_user("csp_yes", can_share_publicly=True)
        denied = _setup_user("csp_no", can_share_publicly=False)

    with _public_enabled():
        r1 = _client_for(allowed).get("/api/permissions/can-share-publicly")
        r2 = _client_for(denied).get("/api/permissions/can-share-publicly")
    assert r1.status_code == 200
    assert r1.get_json()["can_share_publicly"] is True
    assert r2.status_code == 200
    assert r2.get_json()["can_share_publicly"] is False
    _cleanup_ids([allowed, denied], [])


# =============================================================================
# Internal sharing: feature-flag gating (forced off)
# =============================================================================

def test_internal_share_403_when_feature_disabled():
    with _db():
        owner = _setup_user("is_off_owner")
        target = _setup_user("is_off_target")
        rec = _make_recording(owner)

    with _internal_disabled():
        resp = _client_for(owner).post(
            f"/api/recordings/{rec}/share-internal", json={"user_id": target},
        )
    assert resp.status_code == 403, resp.data
    with _db():
        assert InternalShare.query.filter_by(recording_id=rec).count() == 0
    _cleanup_ids([owner, target], [rec])


def test_shared_with_me_403_when_feature_disabled():
    with _db():
        user = _setup_user("swm_off")
    with _internal_disabled():
        resp = _client_for(user).get("/api/recordings/shared-with-me")
    assert resp.status_code == 403, resp.data
    _cleanup_ids([user], [])


# =============================================================================
# Internal sharing: ownership / IDOR boundaries (feature forced on)
# =============================================================================

@pytest.mark.usefixtures('search_level_everyone')
def test_internal_share_owner_can_share_and_recipient_sees_it():
    """Happy path + visibility: owner shares -> recipient appears in
    shares-internal AND the recording appears in the recipient's
    shared-with-me, while a third party sees neither."""
    with _db():
        owner = _setup_user("isb_owner")
        recipient = _setup_user("isb_recipient")
        rec = _make_recording(owner, "team rec")

    with _internal_enabled():
        post = _client_for(owner).post(
            f"/api/recordings/{rec}/share-internal", json={"user_id": recipient},
        )
        assert post.status_code == 201, post.data

        listing = _client_for(owner).get(f"/api/recordings/{rec}/shares-internal")
        assert listing.status_code == 200
        user_ids = {s["user_id"] for s in listing.get_json()["shares"]}
        assert recipient in user_ids
        assert owner in user_ids  # owner entry is injected at the front

        swm = _client_for(recipient).get("/api/recordings/shared-with-me")
        assert swm.status_code == 200
        rec_ids = {r["id"] for r in swm.get_json()}
        assert rec in rec_ids, "recipient cannot see the recording shared with them"

    _cleanup_ids([owner, recipient], [rec])


def test_internal_share_nonowner_without_reshare_denied():
    """IDOR: a user who does NOT own and was NOT granted reshare cannot share
    the recording with anyone (403/404). No InternalShare is created."""
    with _db():
        owner = _setup_user("isn_owner")
        attacker = _setup_user("isn_attacker")
        third = _setup_user("isn_third")
        rec = _make_recording(owner)

    with _internal_enabled():
        resp = _client_for(attacker).post(
            f"/api/recordings/{rec}/share-internal", json={"user_id": third},
        )
    assert resp.status_code in (403, 404), resp.data
    with _db():
        assert InternalShare.query.filter_by(
            recording_id=rec, shared_with_user_id=third
        ).count() == 0, "Non-owner without reshare created an internal share (IDOR)"
    _cleanup_ids([owner, attacker, third], [rec])


def test_shares_internal_third_party_cannot_view():
    """IDOR: a third party (not owner, not recipient) cannot list a recording's
    internal shares (403/404)."""
    with _db():
        owner = _setup_user("siv_owner")
        recipient = _setup_user("siv_recipient")
        third = _setup_user("siv_third")
        rec = _make_recording(owner)
        _make_internal_share(rec, owner, recipient)

    with _internal_enabled():
        resp = _client_for(third).get(f"/api/recordings/{rec}/shares-internal")
    assert resp.status_code in (403, 404), resp.data
    _cleanup_ids([owner, recipient, third], [rec])


def test_shared_with_me_returns_only_callers_shares():
    """shared-with-me returns ONLY recordings shared with the caller, not
    recordings shared with other users."""
    with _db():
        owner = _setup_user("swmo_owner")
        me = _setup_user("swmo_me")
        other = _setup_user("swmo_other")
        rec_for_me = _make_recording(owner, "for me")
        rec_for_other = _make_recording(owner, "for other")
        _make_internal_share(rec_for_me, owner, me)
        _make_internal_share(rec_for_other, owner, other)

    with _internal_enabled():
        resp = _client_for(me).get("/api/recordings/shared-with-me")
    assert resp.status_code == 200
    rec_ids = {r["id"] for r in resp.get_json()}
    assert rec_for_me in rec_ids
    assert rec_for_other not in rec_ids, (
        "shared-with-me leaked a recording shared with a DIFFERENT user"
    )
    _cleanup_ids([owner, me, other], [rec_for_me, rec_for_other])


# =============================================================================
# Revoke internal share: only the owner (grantor) may revoke
# =============================================================================

def test_revoke_internal_share_third_party_denied_and_survives():
    """IDOR: a third party cannot revoke an internal share (403) and it survives."""
    with _db():
        owner = _setup_user("rev_owner")
        recipient = _setup_user("rev_recipient")
        third = _setup_user("rev_third")
        rec = _make_recording(owner)
        share_id = _make_internal_share(rec, owner, recipient)

    with _internal_enabled():
        resp = _client_for(third).delete(f"/api/internal-shares/{share_id}")
    assert resp.status_code in (403, 404), resp.data
    with _db():
        assert db.session.get(InternalShare, share_id) is not None, (
            "IDOR: third party revoked an internal share they don't own"
        )
    _cleanup_ids([owner, recipient, third], [rec])


def test_revoke_internal_share_recipient_cannot_revoke():
    """Per the route's 'only owner can revoke' rule, even the RECIPIENT of the
    share cannot revoke it (403); the share survives."""
    with _db():
        owner = _setup_user("revr_owner")
        recipient = _setup_user("revr_recipient")
        rec = _make_recording(owner)
        share_id = _make_internal_share(rec, owner, recipient)

    with _internal_enabled():
        resp = _client_for(recipient).delete(f"/api/internal-shares/{share_id}")
    assert resp.status_code == 403, resp.data
    with _db():
        assert db.session.get(InternalShare, share_id) is not None, (
            "Recipient revoked an internal share owned by someone else"
        )
    _cleanup_ids([owner, recipient], [rec])


def test_revoke_internal_share_owner_succeeds():
    """The grantor/owner of the share can revoke it (200) and it is deleted."""
    with _db():
        owner = _setup_user("revo_owner")
        recipient = _setup_user("revo_recipient")
        rec = _make_recording(owner)
        share_id = _make_internal_share(rec, owner, recipient)

    with _internal_enabled():
        resp = _client_for(owner).delete(f"/api/internal-shares/{share_id}")
    assert resp.status_code == 200, resp.data
    assert resp.get_json()["success"] is True
    with _db():
        assert db.session.get(InternalShare, share_id) is None
    _cleanup_ids([owner, recipient], [rec])


def test_revoke_internal_share_requires_login():
    with _db():
        owner = _setup_user("revl_owner")
        recipient = _setup_user("revl_recipient")
        rec = _make_recording(owner)
        share_id = _make_internal_share(rec, owner, recipient)

    with _internal_enabled():
        resp = _anon_client().delete(f"/api/internal-shares/{share_id}")
    assert resp.status_code in (302, 401), resp.status_code
    with _db():
        assert db.session.get(InternalShare, share_id) is not None
    _cleanup_ids([owner, recipient], [rec])


# --- module teardown: sweep any stragglers ---------------------------------

def teardown_module(module):
    with app.app_context():
        prefixes = (
            "pv_", "cs_", "audio_", "ges_", "ls_", "us_", "ds_", "srch_",
            "csp_", "is_", "isb_", "isn_", "siv_", "swm", "rev",
        )
        users = User.query.filter(
            db.or_(*[User.username.like(f"{p}%") for p in prefixes])
        ).all()
        for u in users:
            for rec in Recording.query.filter_by(user_id=u.id).all():
                Share.query.filter_by(recording_id=rec.id).delete()
                InternalShare.query.filter_by(recording_id=rec.id).delete()
                SharedRecordingState.query.filter_by(recording_id=rec.id).delete()
                db.session.delete(rec)
            db.session.delete(u)
        db.session.commit()


if __name__ == "__main__":
    # Standalone run: create the schema (pytest's conftest session fixture does
    # this automatically) before invoking pytest on this file.
    from src.init_db import initialize_database
    with app.app_context():
        initialize_database(app)
    import pytest as _pytest
    raise SystemExit(_pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


# =============================================================================
# Changing the permissions of an existing share (D#517)
# =============================================================================

def _share_flags(share_id):
    with _db():
        share = db.session.get(InternalShare, share_id)
        return None if share is None else (bool(share.can_edit), bool(share.can_reshare))


def _modified_logs(share_id):
    """The changes of a share in the audit log, as old and new flags."""
    from src.models import AuditEvent
    with _db():
        share = db.session.get(InternalShare, share_id)
        # The id of a deleted share is given out again on SQLite: only the
        # rows of this share's recording and recipient are its own.
        if share is None:
            return []
        return [{'old': {'can_edit': row.details['old_can_edit'], 'can_reshare': row.details['old_can_reshare']},
                 'new': {'can_edit': row.details['can_edit'], 'can_reshare': row.details['can_reshare']}}
                for row in AuditEvent.query.filter_by(
                    event='share.internal.changed', recording_id=share.recording_id,
                    target_user_id=share.shared_with_user_id).order_by(AuditEvent.id)
                if row.details.get('share_id') == share_id and row.created_at >= share.created_at]


def _patch_share(user_id, share_id, body):
    return _client_for(user_id).patch(f"/api/internal-shares/{share_id}", json=body)


def test_update_internal_share_grantor_changes_permissions():
    with _db():
        owner = _setup_user("up_owner")
        recip = _setup_user("up_recip")
        rec = _make_recording(owner)
        share_id = _make_internal_share(rec, owner, recip)
    try:
        with _internal_enabled():
            resp = _patch_share(owner, share_id, {"can_edit": True})
        assert resp.status_code == 200, resp.get_json()
        body = resp.get_json()
        assert body["share"]["id"] == share_id
        assert body["share"]["can_edit"] is True and body["share"]["can_reshare"] is False
        assert _share_flags(share_id) == (True, False)
        assert _modified_logs(share_id) == [{"old": {"can_edit": False, "can_reshare": False},
                                             "new": {"can_edit": True, "can_reshare": False}}]
    finally:
        _cleanup_ids([owner, recip], [rec])


def test_update_internal_share_keeps_inbox_state_and_id():
    with _db():
        owner = _setup_user("upst_owner")
        recip = _setup_user("upst_recip")
        rec = _make_recording(owner)
        share_id = _make_internal_share(rec, owner, recip)
        db.session.add(SharedRecordingState(recording_id=rec, user_id=recip, is_inbox=False, is_highlighted=True))
        db.session.commit()
    try:
        with _internal_enabled():
            assert _patch_share(owner, share_id, {"can_reshare": True}).status_code == 200
        with _db():
            state = SharedRecordingState.query.filter_by(recording_id=rec, user_id=recip).one()
            assert (state.is_inbox, state.is_highlighted) == (False, True)
            assert InternalShare.query.filter_by(recording_id=rec).count() == 1
    finally:
        _cleanup_ids([owner, recip], [rec])


def test_update_internal_share_unchanged_is_noop():
    with _db():
        owner = _setup_user("upn_owner")
        recip = _setup_user("upn_recip")
        rec = _make_recording(owner)
        share_id = _make_internal_share(rec, owner, recip, can_edit=True)
    try:
        with _internal_enabled():
            resp = _patch_share(owner, share_id, {"can_edit": True, "can_reshare": False})
        assert resp.status_code == 200
        assert _modified_logs(share_id) == []
    finally:
        _cleanup_ids([owner, recip], [rec])


def test_update_internal_share_third_party_recipient_and_recording_owner_denied():
    """Only the person who granted the share may change it, not the recipient,
    an outsider, or the recording owner when someone else granted it."""
    with _db():
        owner = _setup_user("upd_owner")
        delegate = _setup_user("upd_deleg")
        recip = _setup_user("upd_recip")
        outsider = _setup_user("upd_out")
        rec = _make_recording(owner)
        _make_internal_share(rec, owner, delegate, can_edit=True, can_reshare=True)
        share_id = _make_internal_share(rec, delegate, recip)
    try:
        with _internal_enabled():
            for user in (outsider, recip, owner):
                resp = _patch_share(user, share_id, {"can_edit": True})
                assert resp.status_code == 403, (user, resp.status_code)
                assert resp.get_json()["code"] == "share_update_denied"
        assert _share_flags(share_id) == (False, False)
        assert _modified_logs(share_id) == []
    finally:
        _cleanup_ids([owner, delegate, recip, outsider], [rec])


def test_update_internal_share_requires_login_and_internal_sharing():
    with _db():
        owner = _setup_user("upl_owner")
        recip = _setup_user("upl_recip")
        rec = _make_recording(owner)
        share_id = _make_internal_share(rec, owner, recip)
    try:
        with _internal_enabled():
            resp = _anon_client().patch(f"/api/internal-shares/{share_id}", json={"can_edit": True})
            assert resp.status_code in (302, 401), resp.status_code
        with _internal_disabled():
            assert _patch_share(owner, share_id, {"can_edit": True}).status_code == 403
        assert _share_flags(share_id) == (False, False)
    finally:
        _cleanup_ids([owner, recip], [rec])


def test_update_internal_share_above_ceiling_denied():
    """A delegate without edit permission cannot turn edit on for someone else."""
    with _db():
        owner = _setup_user("upc_owner")
        delegate = _setup_user("upc_deleg")
        recip = _setup_user("upc_recip")
        rec = _make_recording(owner)
        _make_internal_share(rec, owner, delegate, can_edit=False, can_reshare=True)
        share_id = _make_internal_share(rec, delegate, recip)
    try:
        with _internal_enabled():
            resp = _patch_share(delegate, share_id, {"can_edit": True})
            assert resp.status_code == 403
            assert resp.get_json()["code"] == "reshare_edit_not_permitted"
            # Re-share is within the delegate's own permissions
            assert _patch_share(delegate, share_id, {"can_reshare": True}).status_code == 200
        assert _share_flags(share_id) == (False, True)
    finally:
        _cleanup_ids([owner, delegate, recip], [rec])


def test_update_internal_share_grantor_without_reshare_can_only_narrow():
    """A delegate who has since lost re-share permission cannot turn anything on,
    but can still narrow a share they made, even one above their current flags."""
    with _db():
        owner = _setup_user("upw_owner")
        delegate = _setup_user("upw_deleg")
        recip = _setup_user("upw_recip")
        rec = _make_recording(owner)
        _make_internal_share(rec, owner, delegate, can_edit=False, can_reshare=False)
        share_id = _make_internal_share(rec, delegate, recip, can_edit=True, can_reshare=False)
    try:
        with _internal_enabled():
            resp = _patch_share(delegate, share_id, {"can_reshare": True})
            assert resp.status_code == 403
            assert resp.get_json()["code"] == "recording_share_denied"
            assert _share_flags(share_id) == (True, False)
            assert _patch_share(delegate, share_id, {"can_edit": False}).status_code == 200
        assert _share_flags(share_id) == (False, False)
    finally:
        _cleanup_ids([owner, delegate, recip], [rec])


def test_update_internal_share_lowering_does_not_cascade():
    with _db():
        owner = _setup_user("upk_owner")
        recip = _setup_user("upk_recip")
        third = _setup_user("upk_third")
        fourth = _setup_user("upk_fourth")
        rec = _make_recording(owner)
        share_id = _make_internal_share(rec, owner, recip, can_edit=True, can_reshare=True)
        downstream = _make_internal_share(rec, recip, third, can_edit=True)
    try:
        with _internal_enabled():
            assert _patch_share(owner, share_id, {"can_edit": False, "can_reshare": False}).status_code == 200
        assert _share_flags(share_id) == (False, False)
        assert _share_flags(downstream) == (True, False)
        # The recipient's next share is checked against the lowered flags
        with _internal_enabled():
            resp = _client_for(recip).post(f"/api/recordings/{rec}/share-internal", json={"user_id": fourth})
        assert resp.status_code == 403
    finally:
        _cleanup_ids([owner, recip, third, fourth], [rec])


def test_update_internal_share_group_source_locked():
    with _db():
        owner = _setup_user("upg_owner")
        recip = _setup_user("upg_recip")
        rec = _make_recording(owner)
        share_id = _make_internal_share(rec, owner, recip)
        share = db.session.get(InternalShare, share_id)
        share.source_type = "group_tag"
        db.session.commit()
    try:
        with _internal_enabled():
            resp = _patch_share(owner, share_id, {"can_edit": True})
        assert resp.status_code == 409
        assert resp.get_json()["code"] == "share_source_locked"
        assert _share_flags(share_id) == (False, False)
    finally:
        _cleanup_ids([owner, recip], [rec])


def test_update_internal_share_rejects_bad_bodies():
    with _db():
        owner = _setup_user("upb_owner")
        recip = _setup_user("upb_recip")
        rec = _make_recording(owner)
        share_id = _make_internal_share(rec, owner, recip)
    try:
        with _internal_enabled():
            for body, code in (({}, "share_permissions_required"),
                               ({"other": True}, "share_permissions_required"),
                               ([True], "share_permissions_required"),
                               ({"can_edit": "true"}, "share_permissions_invalid"),
                               ({"can_edit": 1}, "share_permissions_invalid"),
                               ({"can_reshare": None}, "share_permissions_invalid")):
                resp = _patch_share(owner, share_id, body)
                assert resp.status_code == 400, body
                assert resp.get_json()["code"] == code, body
            assert _patch_share(owner, 999999999, {"can_edit": True}).status_code == 404
        assert _share_flags(share_id) == (False, False)
    finally:
        _cleanup_ids([owner, recip], [rec])


def test_share_lists_mark_which_shares_can_be_changed():
    """The share modal and Shared Transcripts flag the manual shares the viewer
    granted, and the overview gives the viewer's own ceiling per recording."""
    with _db():
        owner = _setup_user("upm_owner")
        delegate = _setup_user("upm_deleg")
        recip = _setup_user("upm_recip")
        group = _setup_user("upm_group")
        rec = _make_recording(owner)
        mine = _make_internal_share(rec, owner, delegate, can_edit=False, can_reshare=True)
        theirs = _make_internal_share(rec, delegate, recip)
        by_group = _make_internal_share(rec, owner, group)
        db.session.get(InternalShare, by_group).source_type = "group_folder"
        db.session.commit()
    try:
        with _internal_enabled():
            shares = _client_for(owner).get(f"/api/recordings/{rec}/shares-internal").get_json()["shares"]
            flags = {s["id"]: s.get("permissions_editable") for s in shares}
            assert flags == {None: None, mine: True, theirs: False, by_group: False}

            overview = _client_for(delegate).get("/api/shares/overview").get_json()
            entry = next(e for e in overview["shared_by_me"] if e["recording_id"] == rec)
            assert entry["grantable"] == {"can_edit": False, "can_reshare": True}
            assert [p["permissions_editable"] for p in entry["recipients"]] == [True]

            overview = _client_for(owner).get("/api/shares/overview").get_json()
            entry = next(e for e in overview["shared_by_me"] if e["recording_id"] == rec)
            assert entry["grantable"] == {"can_edit": True, "can_reshare": True}
            assert {p["share_id"]: p["permissions_editable"] for p in entry["recipients"]} == {
                mine: True, by_group: False}
    finally:
        _cleanup_ids([owner, delegate, recip, group], [rec])


# =============================================================================
# Share picker: search and sharing with several people at once (D#519)
# =============================================================================

def _usernames_shown(value=True):
    """The search scope that follows show_usernames_in_ui: everyone when shown, else exact.

    The levels themselves are covered in tests/test_user_search_scope.py.
    """
    import src.services.user_lookup as user_lookup
    return _flag("search_scope", lambda: "everyone" if value else "exact", user_lookup)


def _search(user_id, q):
    resp = _client_for(user_id).get("/api/users/search", query_string={"q": q})
    assert resp.status_code == 200
    return resp.get_json()


def test_users_search_short_query_returns_no_directory():
    with _db():
        searcher = _setup_user("ps_short")
        other = _setup_user("ps_other")
    try:
        with _internal_enabled():
            for shown in (True, False):
                with _usernames_shown(shown):
                    assert _search(searcher, "") == []
                    assert _search(searcher, "p") == []
                    assert _search(searcher, " p ") == []
    finally:
        _cleanup_ids([searcher, other], [])


def test_users_search_limits_and_orders_matches():
    tok = uuid.uuid4().hex[:8]
    with _db():
        ids = []
        for i in reversed(range(12)):
            u = User(username=f"{tok}u{i:02d}", email=f"{tok}u{i:02d}@local.test", password="x")
            db.session.add(u)
            db.session.commit()
            ids.append(u.id)
        searcher_id = ids[-1]  # the user named ...u00
    try:
        with _internal_enabled(), _usernames_shown():
            names = [u["username"] for u in _search(searcher_id, tok)]
        assert names == [f"{tok}u{i:02d}" for i in range(1, 11)]
    finally:
        _cleanup_ids(ids, [])


def test_users_search_matches_only_a_full_email():
    tok = uuid.uuid4().hex[:8]
    with _db():
        searcher = _setup_user("ps_mail")
        u = User(username=f"plain_{tok}", email=f"z{tok}x@corp.local.test", password="x")
        db.session.add(u)
        db.session.commit()
        target = u.id
    try:
        for shown in (True, False):
            with _internal_enabled(), _usernames_shown(shown):
                # Part of an address finds nobody, the full address its account
                assert _search(searcher, f"z{tok}x@corp") == []
                found = _search(searcher, f"Z{tok}X@corp.local.test")
                assert found == [{"id": target, "username": f"plain_{tok}"}]
    finally:
        _cleanup_ids([searcher, target], [])


def test_users_search_hidden_usernames_still_exact():
    tok = uuid.uuid4().hex[:8]
    with _db():
        searcher = _setup_user("ps_hide")
        u = User(username=f"exact_{tok}", email=f"exact_{tok}@local.test", password="x")
        db.session.add(u)
        db.session.commit()
        target = u.id
    try:
        with _internal_enabled(), _usernames_shown(False):
            assert _search(searcher, f"exact_{tok[:4]}") == []
            assert _search(searcher, f"exact_{tok}") == [{"id": target, "username": f"exact_{tok}"}]
    finally:
        _cleanup_ids([searcher, target], [])


def _batch(user_id, rec, body):
    return _client_for(user_id).post(f"/api/recordings/{rec}/share-internal", json=body)


def _rows(rec):
    with _db():
        return {s.shared_with_user_id: (bool(s.can_edit), bool(s.can_reshare), s.owner_id, s.source_type)
                for s in InternalShare.query.filter_by(recording_id=rec).all()}


@pytest.mark.usefixtures('search_level_everyone')
def test_share_internal_user_ids_batch():
    from src.models import AuditEvent
    with _db():
        owner = _setup_user("pb_owner")
        a = _setup_user("pb_a")
        b = _setup_user("pb_b")
        rec = _make_recording(owner)
    try:
        with _internal_enabled():
            resp = _batch(owner, rec, {"user_ids": [a, b], "can_edit": True})
        assert resp.status_code == 200, resp.get_json()
        body = resp.get_json()
        assert body["shared_count"] == 2
        assert [(r["user_id"], r["status"]) for r in body["results"]] == [(a, "shared"), (b, "shared")]
        assert all(r["share"]["can_edit"] is True for r in body["results"])
        assert _rows(rec) == {a: (True, False, owner, "manual"), b: (True, False, owner, "manual")}
        with _db():
            assert {s.user_id for s in SharedRecordingState.query.filter_by(recording_id=rec, is_inbox=True)} == {a, b}
            assert {row.target_user_id for row in AuditEvent.query.filter_by(
                event="share.internal.created", recording_id=rec, actor_user_id=owner)} >= {a, b}
        with _internal_enabled():
            listed = _client_for(owner).get(f"/api/recordings/{rec}/shares-internal").get_json()["shares"]
        assert {s["user_id"] for s in listed} == {owner, a, b}
    finally:
        _cleanup_ids([owner, a, b], [rec])


@pytest.mark.usefixtures('search_level_everyone')
def test_share_internal_user_ids_mixed_results():
    """Already shared, unknown, owner, self and duplicate ids are reported or
    collapsed, and do not block the others."""
    with _db():
        owner = _setup_user("pm_owner")
        delegate = _setup_user("pm_deleg")
        existing = _setup_user("pm_exist")
        new = _setup_user("pm_new")
        rec = _make_recording(owner)
        _make_internal_share(rec, owner, delegate, can_edit=True, can_reshare=True)
        _make_internal_share(rec, owner, existing, can_edit=False, can_reshare=False)
    try:
        with _internal_enabled():
            resp = _batch(delegate, rec, {"user_ids": [existing, new, new, 999999999, owner, delegate],
                                          "can_edit": True})
        assert resp.status_code == 200, resp.get_json()
        assert [(r["user_id"], r["status"]) for r in resp.get_json()["results"]] == [
            (existing, "already_shared"), (new, "shared"), (999999999, "not_found"),
            (owner, "share_with_owner"), (delegate, "share_with_self")]
        rows = _rows(rec)
        assert rows[existing] == (False, False, owner, "manual")
        assert rows[new] == (True, False, delegate, "manual")
        assert len(rows) == 3
    finally:
        _cleanup_ids([owner, delegate, existing, new], [rec])


def test_share_internal_user_ids_rejects_bad_requests_without_writing():
    with _db():
        owner = _setup_user("pr_owner")
        a = _setup_user("pr_a")
        rec = _make_recording(owner)
    try:
        bad = [
            ({"user_ids": [a], "user_id": a}, "share_recipients_conflict"),
            ({"user_ids": []}, "share_recipients_invalid"),
            ({"user_ids": a}, "share_recipients_invalid"),
            ({"user_ids": [True]}, "share_recipients_invalid"),
            ({"user_ids": [str(a)]}, "share_recipients_invalid"),
            ({"user_ids": [a, 0]}, "share_recipients_invalid"),
            ({"user_ids": [a, -3]}, "share_recipients_invalid"),
            ({"user_ids": [a, 1.5]}, "share_recipients_invalid"),
            ({"user_ids": list(range(1000000, 1000026))}, "share_recipients_invalid"),
            ({"user_ids": [a], "can_edit": "yes"}, "share_permissions_invalid"),
            ({"user_ids": [a], "can_reshare": 1}, "share_permissions_invalid"),
        ]
        with _internal_enabled():
            for body, code in bad:
                resp = _batch(owner, rec, body)
                assert resp.status_code == 400, body
                assert resp.get_json()["code"] == code, body
        assert _rows(rec) == {}
    finally:
        _cleanup_ids([owner, a], [rec])


@pytest.mark.usefixtures('search_level_everyone')
def test_share_internal_user_ids_access_and_ceiling():
    with _db():
        owner = _setup_user("pa_owner")
        viewer = _setup_user("pa_view")
        limited = _setup_user("pa_limit")
        outsider = _setup_user("pa_out")
        target = _setup_user("pa_target")
        rec = _make_recording(owner)
        _make_internal_share(rec, owner, viewer)
        _make_internal_share(rec, owner, limited, can_edit=False, can_reshare=True)
    try:
        with _internal_enabled():
            resp = _batch(outsider, rec, {"user_ids": [target]})
            assert resp.status_code == 404
            resp = _batch(viewer, rec, {"user_ids": [target]})
            assert resp.status_code == 403 and resp.get_json()["code"] == "recording_share_denied"
            resp = _batch(limited, rec, {"user_ids": [target], "can_edit": True})
            assert resp.status_code == 403 and resp.get_json()["code"] == "reshare_edit_not_permitted"
            assert target not in _rows(rec)
            with _internal_disabled():
                assert _batch(owner, rec, {"user_ids": [target]}).status_code == 403
            resp = _batch(limited, rec, {"user_ids": [target], "can_reshare": True})
            assert resp.status_code == 200
        assert _rows(rec)[target] == (False, True, limited, "manual")
    finally:
        _cleanup_ids([owner, viewer, limited, outsider, target], [rec])


@pytest.mark.usefixtures('search_level_everyone')
def test_share_internal_single_user_id_unchanged():
    """The one-person body keeps its responses: 201, 409, 404, 400."""
    with _db():
        owner = _setup_user("pu_owner")
        a = _setup_user("pu_a")
        rec = _make_recording(owner)
    try:
        with _internal_enabled():
            resp = _batch(owner, rec, {"user_id": a, "can_edit": True})
            assert resp.status_code == 201 and resp.get_json()["share"]["can_edit"] is True
            assert _batch(owner, rec, {"user_id": a}).status_code == 409
            assert _batch(owner, rec, {"user_id": 999999999}).status_code == 404
            assert _batch(owner, rec, {"user_id": owner}).status_code == 400
            assert _batch(owner, rec, {}).status_code == 400
    finally:
        _cleanup_ids([owner, a], [rec])


# --- #600: a boolean user_id is not a user id --------------------------------

def _account_one():
    """Account 1, created for the test when the shared DB has none. Returns
    (id, created)."""
    with _db():
        if db.session.get(User, 1) is not None:
            return 1, False
        tok = uuid.uuid4().hex[:8]
        db.session.add(User(id=1, username=f"one_{tok}", email=f"one_{tok}@local.test", password="x"))
        db.session.commit()
        return 1, True


def test_share_internal_true_does_not_share_account_1():
    one, created = _account_one()
    with _db():
        owner = _setup_user("p600_owner")
        rec = _make_recording(owner)
    assert owner != 1
    try:
        with _internal_enabled():
            for value in (True, False, "2", 1.0, 0, -4, None, [one]):
                resp = _batch(owner, rec, {"user_id": value, "can_edit": False, "can_reshare": False})
                assert resp.status_code == 400, value
                assert resp.get_json()["code"] == "user_id_required", value
        assert _rows(rec) == {}
        with _db():
            assert SharedRecordingState.query.filter_by(recording_id=rec, user_id=one).count() == 0
    finally:
        _cleanup_ids([owner] + ([one] if created else []), [rec])


def test_share_internal_user_ids_true_stays_invalid():
    with _db():
        owner = _setup_user("p600b_owner")
        other = _setup_user("p600b_other")
        rec = _make_recording(owner)
    try:
        with _internal_enabled():
            resp = _batch(owner, rec, {"user_ids": [True, other]})
        assert resp.status_code == 400
        assert resp.get_json()["code"] == "share_recipients_invalid"
        assert _rows(rec) == {}
    finally:
        _cleanup_ids([owner, other], [rec])


@pytest.mark.usefixtures('search_level_everyone')
def test_share_internal_single_user_id_unchanged():
    with _db():
        owner = _setup_user("p600c_owner")
        other = _setup_user("p600c_other")
        rec = _make_recording(owner)
    try:
        with _internal_enabled():
            resp = _batch(owner, rec, {"user_id": other, "can_edit": True})
            assert resp.status_code == 201, resp.get_json()
            assert resp.get_json()["share"]["user_id"] == other
            assert resp.get_json()["share"]["can_edit"] is True
            assert _batch(owner, rec, {"user_id": other}).status_code == 409
            assert _batch(owner, rec, {"user_id": 999999999}).status_code == 404
            assert _batch(owner, rec, {"user_id": owner}).status_code == 400
            empty = _batch(owner, rec, {})
            assert empty.status_code == 400
            assert empty.get_json()["code"] == "user_id_required"
        assert set(_rows(rec)) == {other}
    finally:
        _cleanup_ids([owner, other], [rec])


# =============================================================================
# Revoking a share removes the whole reshare chain below it (#740)
# =============================================================================

def _remaining_pairs(rec):
    with _db():
        return sorted((s.owner_id, s.shared_with_user_id)
                      for s in InternalShare.query.filter_by(recording_id=rec).all())


def _can_open(rec, user_id):
    with _db(), _internal_enabled():
        return app_module.has_recording_access(db.session.get(Recording, rec),
                                               db.session.get(User, user_id))


def test_revoking_root_revokes_transitive_reshare_chain():
    with _db():
        owner = _setup_user("revc_owner")
        a, b, c = (_setup_user(f"revc_{n}") for n in "abc")
        rec = _make_recording(owner)
        root = _make_internal_share(rec, owner, a, can_edit=True, can_reshare=True)
        _make_internal_share(rec, a, b, can_edit=True, can_reshare=True)
        _make_internal_share(rec, b, c, can_edit=True, can_reshare=True)

    with _internal_enabled():
        resp = _client_for(owner).delete(f"/api/internal-shares/{root}")
    assert resp.status_code == 200, resp.data
    body = resp.get_json()
    assert (body["revoked_count"], body["cascaded"]) == (3, 2)
    assert _remaining_pairs(rec) == []
    assert _can_open(rec, owner)
    assert not any(_can_open(rec, u) for u in (a, b, c))
    _cleanup_ids([owner, a, b, c], [rec])


def test_revoking_root_keeps_sibling_reshare_branch():
    with _db():
        owner = _setup_user("revs_owner")
        a, b, c, d = (_setup_user(f"revs_{n}") for n in "abcd")
        rec = _make_recording(owner)
        root = _make_internal_share(rec, owner, a, can_reshare=True)
        _make_internal_share(rec, owner, b, can_reshare=True)
        _make_internal_share(rec, a, c, can_reshare=True)
        _make_internal_share(rec, b, d, can_reshare=True)

    with _internal_enabled():
        resp = _client_for(owner).delete(f"/api/internal-shares/{root}")
    body = resp.get_json()
    assert (body["revoked_count"], body["cascaded"]) == (2, 1)
    assert _remaining_pairs(rec) == sorted([(owner, b), (b, d)])
    _cleanup_ids([owner, a, b, c, d], [rec])


def test_revoking_middle_share_revokes_only_the_chain_below_it():
    with _db():
        owner = _setup_user("revm_owner")
        a, b, c, d = (_setup_user(f"revm_{n}") for n in "abcd")
        rec = _make_recording(owner)
        _make_internal_share(rec, owner, a, can_reshare=True)
        middle = _make_internal_share(rec, a, b, can_reshare=True)
        _make_internal_share(rec, b, c, can_reshare=True)
        _make_internal_share(rec, c, d, can_reshare=True)

    with _internal_enabled():
        resp = _client_for(a).delete(f"/api/internal-shares/{middle}")
    body = resp.get_json()
    assert (body["revoked_count"], body["cascaded"]) == (3, 2)
    assert _remaining_pairs(rec) == [(owner, a)]
    _cleanup_ids([owner, a, b, c, d], [rec])
