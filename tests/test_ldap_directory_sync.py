"""The directory check of LDAP accounts (src/auth/ldap_sync.py, LDAP_SYNC_MINUTES).

The directory is the MOCK_SYNC server in memory of tests/test_ldap_signin.py.
Accounts are made by a real LDAP sign-in against it, so their ldap_id is the
one a sign-in stores.

SHARED-DB: every account of these tests has an address at ldap.test and is
removed afterwards; the admin right of other accounts, when a test takes it
away, is given back.
"""
import json
import uuid
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import patch

import pytest

from src.app import app, bcrypt, db
from src.auth import ldap_signin, ldap_sync
from src.config import startup
from src.models import APIToken, PushSubscription, User, Webhook, WebhookDelivery
from src.services import audit
from src.services.account_approval import other_admins
from src.utils.token_auth import hash_token
from tests.audit_log_support import max_id, reset_audit_settings, rows_after
from tests.ldap_support import clear_ldap_env, get_user, remove_accounts, sign_in
from tests.test_ldap_signin import (ADDRESS, GROUPS, PASSWORD, PEOPLE, SERVICE_DN, SERVICE_PASSWORD,
                                    MockDirectory)


@pytest.fixture
def directory(monkeypatch):
    clear_ldap_env(monkeypatch)
    for name in ("ADMIN_USERNAME", "ADMIN_EMAIL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LDAP_ENABLED", "true")
    monkeypatch.setenv("LDAP_URL", "ldaps://ldap.example.test")
    monkeypatch.setenv("LDAP_BIND_DN", SERVICE_DN)
    monkeypatch.setenv("LDAP_BIND_PASSWORD", SERVICE_PASSWORD)
    monkeypatch.setenv("LDAP_USER_BASE", PEOPLE)
    mock = MockDirectory()
    monkeypatch.setattr(ldap_signin, "_server", lambda cfg: mock.server)
    monkeypatch.setattr(ldap_signin, "_connection", mock.connection)
    prev = app.config.get("WTF_CSRF_ENABLED")
    app.config["WTF_CSRF_ENABLED"] = False
    with app.app_context():
        reset_audit_settings()
        audit.flush()
        audit.reset_memory()
    yield mock
    app.config["WTF_CSRF_ENABLED"] = prev
    with app.app_context():
        audit.flush()
        db.session.rollback()
        users = User.query.filter(User.email.like("%@ldap.test")).all()
        user_ids = [user.id for user in users]
        if user_ids:
            hook_ids = [wid for (wid,) in db.session.query(Webhook.id).filter(Webhook.user_id.in_(user_ids))]
            if hook_ids:
                WebhookDelivery.query.filter(WebhookDelivery.webhook_id.in_(hook_ids)).delete(
                    synchronize_session=False)
                Webhook.query.filter(Webhook.id.in_(hook_ids)).delete(synchronize_session=False)
        for user in users:
            PushSubscription.query.filter_by(user_id=user.id).delete()
        remove_accounts("%@ldap.test", with_tokens=True)
        db.session.commit()


def _member(directory, *groups, **attributes):
    """A directory person with an account from a first sign-in. Returns (uid attribute, account id)."""
    uid_attr, _email, _ldap_id = directory.add(groups=[f"cn={g},{GROUPS}" for g in groups], **attributes)
    uid, refusal, _method = sign_in(uid_attr, PASSWORD, ADDRESS)
    assert refusal is None, refusal
    return uid_attr, uid


def _dn(uid_attr):
    return f"uid={uid_attr},{PEOPLE}"


def _set_groups(directory, uid_attr, *groups):
    directory.server.dit[_dn(uid_attr)]["memberOf"] = [f"cn={g},{GROUPS}".encode() for g in groups]


def _remove(directory, uid_attr):
    directory._admin.strategy.remove_entry(_dn(uid_attr))


def _run(*uids):
    with app.app_context():
        return ldap_sync.run(user_ids=list(uids))


def _with_access(uid):
    """An API token and a push subscription; returns the plain token."""
    plain = f"dsync-{uuid.uuid4().hex}"
    with app.app_context():
        db.session.add(APIToken(user_id=uid, token_hash=hash_token(plain), name="sync test"))
        db.session.add(PushSubscription(user_id=uid, endpoint=f"https://push.example.test/{uuid.uuid4().hex}",
                                        p256dh_key="k", auth_key="a"))
        db.session.commit()
    return plain


def _session_client(uid):
    client = app.test_client()
    with app.app_context():
        login_id = db.session.get(User, uid).get_id()
    with client.session_transaction() as sess:
        sess["_user_id"] = login_id
        sess["_fresh"] = True
    return client


def _signed_in(client):
    return client.get("/api/v1/users/me").status_code == 200


def _with_token(plain):
    return app.test_client().get("/api/v1/users/me", headers={"Authorization": f"Bearer {plain}"}).status_code


def _local(**columns):
    s = uuid.uuid4().hex[:8]
    with app.app_context():
        user = User(username=f"dsl_{s}", email=f"dsl_{s}@ldap.test",
                    password=bcrypt.generate_password_hash("Local-Pass-83!").decode(), approved=True, **columns)
        db.session.add(user)
        db.session.commit()
        return user.id


@contextmanager
def _only_admin(uid):
    with app.app_context():
        others = [u.id for u in User.query.filter(User.is_admin.is_(True), User.id != uid).all()]
        User.query.filter(User.id.in_(others)).update({"is_admin": False}, synchronize_session=False)
        db.session.commit()
    try:
        yield
    finally:
        with app.app_context():
            db.session.rollback()
            User.query.filter(User.id.in_(others)).update({"is_admin": True}, synchronize_session=False)
            db.session.commit()


# --- The setting ------------------------------------------------------------------------

@pytest.mark.parametrize("value, expected", [(None, 60), ("", 60), ("15", 15), ("0", 0), ("-5", 0),
                                             ("abc", 60), ("2.5", 2), ("999999", ldap_sync.MAX_MINUTES)])
def test_sync_minutes(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("LDAP_SYNC_MINUTES", raising=False)
    else:
        monkeypatch.setenv("LDAP_SYNC_MINUTES", value)
    assert ldap_sync.sync_minutes() == expected


def test_no_thread_without_ldap_or_with_zero(monkeypatch, directory):
    import threading
    started = []
    monkeypatch.setattr(threading.Thread, "start", lambda self: started.append(self.name))
    monkeypatch.setenv("LDAP_SYNC_MINUTES", "0")
    startup.initialize_directory_sync(app)
    monkeypatch.setenv("LDAP_SYNC_MINUTES", "30")
    monkeypatch.setenv("LDAP_ENABLED", "false")
    startup.initialize_directory_sync(app)
    assert started == []
    monkeypatch.setenv("LDAP_ENABLED", "true")
    startup.initialize_directory_sync(app)
    assert started == ["DirectorySync"]


def test_the_check_is_elected():
    assert startup.DIRECTORY_SYNC_OWNER_LOCK in startup.SINGLE_INSTANCE_LOCKS


def test_ldap_off_is_skipped(monkeypatch):
    monkeypatch.setenv("LDAP_ENABLED", "false")
    with app.app_context():
        assert ldap_sync.run() == {"skipped": "ldap_off"}


# --- Turning accounts off and on --------------------------------------------------------

def test_an_entry_that_is_gone_turns_the_account_off(directory):
    uid_attr, uid = _member(directory)
    other_attr, other = _member(directory)
    plain = _with_access(uid)
    client = _session_client(uid)
    assert _signed_in(client)
    version = get_user(uid).session_version
    with app.app_context():
        start = max_id()
    _remove(directory, uid_attr)
    assert _run(uid, other) == {"accounts": 2, "disabled": 1, "enabled": 0, "admin_changed": 0}
    user = get_user(uid)
    assert user.directory_disabled_at is not None and user.directory_disabled and not user.is_active
    assert user.session_version != version
    assert not _signed_in(client)
    with app.app_context():
        assert APIToken.query.filter_by(user_id=uid, revoked=False).count() == 1
        assert PushSubscription.query.filter_by(user_id=uid).count() == 0
        rows = rows_after(start, event="auth.ldap.disabled")
        assert [(r.target_user_id, r.details, r.actor_kind) for r in rows] == [(uid, {"reason": "gone"}, "system")]
        assert rows_after(start, event="token.revoked", target_user_id=uid) == []
    assert _with_token(plain) == 401
    assert get_user(other).directory_disabled_at is None


def test_outside_the_allowed_groups_turns_off_and_back_in_turns_on(directory, monkeypatch):
    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", "Speakr-Users")
    uid_attr, uid = _member(directory, "speakr-users")
    _keep_attr, keep = _member(directory, "speakr-users")
    plain = _with_access(uid)
    with app.app_context():
        start = max_id()
    _set_groups(directory, uid_attr, "staff")
    assert _run(uid, keep)["disabled"] == 1
    assert _with_token(plain) == 401
    # A second check changes nothing more.
    assert _run(uid, keep)["disabled"] == 0
    assert sign_in(uid_attr, PASSWORD, ADDRESS)[1] == ldap_signin.REFUSAL_GROUP
    _set_groups(directory, uid_attr, "SPEAKR-USERS")
    assert _run(uid, keep)["enabled"] == 1
    assert get_user(uid).directory_disabled_at is None
    assert _with_token(plain) == 200
    assert sign_in(uid_attr, PASSWORD, ADDRESS)[1] is None
    with app.app_context():
        assert [r.details for r in rows_after(start, event="auth.ldap.disabled")] == [{"reason": "not_allowed"}]
        assert [r.target_user_id for r in rows_after(start, event="auth.ldap.enabled")] == [uid]


def test_the_next_ldap_sign_in_turns_the_account_on(directory, monkeypatch):
    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", "speakr-users")
    uid_attr, uid = _member(directory, "speakr-users")
    keep_attr, keep = _member(directory, "speakr-users")
    _set_groups(directory, uid_attr, "staff")
    assert _run(uid, keep)["disabled"] == 1
    _set_groups(directory, uid_attr, "speakr-users")
    with app.app_context():
        start = max_id()
    assert sign_in(uid_attr, PASSWORD, ADDRESS) == (uid, None, "ldap")
    assert get_user(uid).directory_disabled_at is None
    with app.app_context():
        assert [r.target_user_id for r in rows_after(start, event="auth.ldap.enabled")] == [uid]


def test_a_gone_entry_cannot_sign_in(directory):
    uid_attr, uid = _member(directory)
    _keep_attr, keep = _member(directory)
    _remove(directory, uid_attr)
    assert _run(uid, keep)["disabled"] == 1
    # No entry: the sign-in is asked as a local one, and the account has no password.
    assert sign_in(uid_attr, PASSWORD, ADDRESS)[1] == "no_local_password"


def test_the_mark_has_no_effect_while_ldap_is_off(directory, monkeypatch):
    uid_attr, uid = _member(directory)
    _keep_attr, keep = _member(directory)
    _remove(directory, uid_attr)
    assert _run(uid, keep)["disabled"] == 1
    monkeypatch.setenv("LDAP_ENABLED", "false")
    user = get_user(uid)
    assert user.directory_disabled_at is not None and not user.directory_disabled and user.is_active
    assert _signed_in(_session_client(uid))


def test_name_email_and_admin_right_follow_the_entry(directory, monkeypatch):
    monkeypatch.setenv("LDAP_ADMIN_GROUPS", "speakr-admins")
    _local(is_admin=True)  # another administrator
    uid_attr, uid = _member(directory, "staff")
    assert not get_user(uid).is_admin
    with app.app_context():
        start = max_id()
    _set_groups(directory, uid_attr, "staff", "Speakr-Admins")
    directory.server.dit[_dn(uid_attr)]["cn"] = [b"Renamed Person"]
    new_email = f"renamed-{uuid.uuid4().hex[:6]}@ldap.test"
    directory.server.dit[_dn(uid_attr)]["mail"] = [new_email.encode()]
    assert _run(uid)["admin_changed"] == 1
    user = get_user(uid)
    assert user.is_admin and user.name == "Renamed Person" and user.email == new_email
    _set_groups(directory, uid_attr, "staff")
    assert _run(uid)["admin_changed"] == 1
    assert not get_user(uid).is_admin
    with app.app_context():
        rows = rows_after(start, event="admin.user.role_changed", target_user_id=uid)
        assert [r.details for r in rows] == [{"old": False, "new": True, "source": "ldap_groups"},
                                             {"old": True, "new": False, "source": "ldap_groups"}]


def test_the_last_administrator_stays_on(directory, monkeypatch):
    monkeypatch.setenv("LDAP_ADMIN_GROUPS", "speakr-admins")
    uid_attr, uid = _member(directory, "speakr-admins")
    other_attr, other = _member(directory)
    assert get_user(uid).is_admin
    with _only_admin(uid):
        _remove(directory, uid_attr)
        assert _run(uid, other)["disabled"] == 0
        user = get_user(uid)
        assert user.directory_disabled_at is None and user.is_admin


def test_the_bootstrap_administrator_stays_on(directory, monkeypatch):
    uid_attr, uid = _member(directory)
    other_attr, other = _member(directory)
    user = get_user(uid)
    monkeypatch.setenv("ADMIN_USERNAME", user.username)
    monkeypatch.setenv("ADMIN_EMAIL", user.email)
    _remove(directory, uid_attr)
    assert _run(uid, other)["disabled"] == 0
    assert get_user(uid).directory_disabled_at is None


def test_a_turned_off_administrator_is_not_counted(directory, monkeypatch):
    monkeypatch.setenv("LDAP_ADMIN_GROUPS", "speakr-admins")
    first_attr, first = _member(directory, "speakr-admins")
    second_attr, second = _member(directory, "speakr-admins")
    _third_attr, third = _member(directory)
    with _only_admin(first):
        with app.app_context():
            db.session.get(User, second).is_admin = True
            db.session.commit()
        _remove(directory, second_attr)
        assert _run(first, second, third)["disabled"] == 1
        with app.app_context():
            assert other_admins(db.session.get(User, first)) == 0
        # The first is now the last administrator who can use the account.
        _remove(directory, first_attr)
        assert _run(first, second, third)["disabled"] == 0
        assert get_user(first).directory_disabled_at is None


def test_accounts_outside_the_directory_are_not_touched(directory):
    local = _local()
    _attr, member = _member(directory)
    assert _run(local, member)["accounts"] == 1
    user = get_user(local)
    assert user.directory_disabled_at is None


def test_nothing_changes_when_the_directory_cannot_be_asked(directory, monkeypatch):
    uid_attr, uid = _member(directory)
    other_attr, other = _member(directory)
    _remove(directory, uid_attr)
    monkeypatch.setenv("LDAP_BIND_PASSWORD", "wrong-service-password")
    assert _run(uid, other) == {"skipped": "unavailable"}
    assert get_user(uid).directory_disabled_at is None


def test_nothing_changes_when_no_entry_is_found(directory, monkeypatch):
    uid_attr, uid = _member(directory)
    other_attr, other = _member(directory)
    monkeypatch.setenv("LDAP_USER_BASE", "ou=elsewhere,dc=example,dc=test")
    assert _run(uid, other) == {"skipped": "none_found"}
    assert get_user(uid).directory_disabled_at is None and get_user(other).directory_disabled_at is None


@pytest.mark.parametrize("people", [1, 3])
@pytest.mark.parametrize("groups", [(), ("staff",)])
def test_nothing_changes_when_every_account_would_be_turned_off(directory, monkeypatch, people, groups):
    """Groups that cannot be read, or an LDAP_ALLOWED_GROUPS that names no group of anybody."""
    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", "speakr-users")
    made = [_member(directory, "speakr-users") for _ in range(people)]
    tokens = [_with_access(uid) for _attr, uid in made]
    for attr, _uid in made:
        _set_groups(directory, attr, *groups)
    assert _run(*[uid for _attr, uid in made]) == {"skipped": "all_refused"}
    assert [_with_token(plain) for plain in tokens] == [200] * people


def test_nothing_changes_for_a_single_account_that_is_not_found(directory, monkeypatch):
    _attr, uid = _member(directory)
    monkeypatch.setenv("LDAP_USER_BASE", "ou=elsewhere,dc=example,dc=test")
    assert _run(uid) == {"skipped": "none_found"}
    assert get_user(uid).directory_disabled_at is None


def test_administrators_keep_the_right_when_no_entry_has_a_group(directory, monkeypatch):
    monkeypatch.setenv("LDAP_ADMIN_GROUPS", "speakr-admins")
    made = [_member(directory, "speakr-admins") for _ in range(2)] + [_member(directory, "staff")]
    for attr, _uid in made:
        _set_groups(directory, attr)
    assert _run(*[uid for _attr, uid in made]) == {"skipped": "no_groups"}
    assert [get_user(uid).is_admin for _attr, uid in made] == [True, True, False]


def test_an_account_turned_off_earlier_does_not_hide_a_wrong_setting(directory, monkeypatch):
    gone_attr, gone = _member(directory)
    _attr, uid = _member(directory)
    _remove(directory, gone_attr)
    assert _run(gone, uid)["disabled"] == 1
    monkeypatch.setenv("LDAP_ALLOWED_GROUPS", "a-typo")
    assert _run(gone, uid) == {"skipped": "all_refused"}


def _turned_off(directory):
    attr, uid = _member(directory)
    _keep_attr, keep = _member(directory)
    plain = _with_access(uid)
    _remove(directory, attr)
    assert _run(uid, keep)["disabled"] == 1
    return uid, plain


def test_no_meeting_bot_is_sent_for_a_turned_off_account(directory):
    from src.services.meeting_bots import service as bots
    from src.services.meeting_calendar import service as calendar
    uid, _plain = _turned_off(directory)
    with app.app_context():
        user = db.session.get(User, uid)
        user.can_use_meeting_bot = True
        db.session.commit()
        assert not bots.user_allowed(user)
        # A save of the account by an administrator keeps the calendar connected
        with patch.object(calendar, "remove_connection") as removed:
            assert calendar.follow_permission(user) is False
            assert not removed.called
        user.directory_disabled_at = None
        assert bots.user_allowed(user)
        db.session.rollback()


def test_no_webhook_event_is_queued_for_a_turned_off_account(directory):
    from src.models import Webhook
    from src.services import webhook_dispatch
    uid, _plain = _turned_off(directory)
    with app.app_context():
        hook = Webhook(user_id=uid, name="sync test", url="https://hooks.example.test/x", secret="s" * 32, enabled=True)
        db.session.add(hook)
        db.session.commit()
        try:
            with patch.object(Webhook, "event_list", ["recording.created"]), \
                    patch.object(webhook_dispatch, "_deliver_one", return_value=True) as sent:
                assert webhook_dispatch.enqueue_event(db.session, uid, "recording.created", {"recording_id": 0}) == 0
                assert not sent.called
                db.session.get(User, uid).directory_disabled_at = None
                db.session.commit()
                webhook_dispatch.enqueue_event(db.session, uid, "recording.created", {"recording_id": 0})
                assert sent.called
        finally:
            db.session.rollback()
            db.session.delete(db.session.get(Webhook, hook.id))
            db.session.commit()


def test_turning_off_an_account_refuses_only_its_queued_webhook_deliveries(directory):
    uid_attr, uid = _member(directory)
    _keep_attr, keep = _member(directory)
    statuses = ("pending", "failed", "success", "permanent_failure", "refused")
    with app.app_context():
        hooks = {
            "off": Webhook(user_id=uid, name="off", url="https://hooks.example.test/off", secret="s" * 32,
                           enabled=True),
            "keep": Webhook(user_id=keep, name="keep", url="https://hooks.example.test/keep", secret="s" * 32,
                            enabled=True),
        }
        db.session.add_all(hooks.values())
        db.session.commit()
        hook_ids = {key: hook.id for key, hook in hooks.items()}
        rows = {}
        for key, hook in hooks.items():
            for status in statuses:
                delivery = WebhookDelivery(
                    webhook_id=hook.id,
                    event_id=str(uuid.uuid4()),
                    event_type="recording.created",
                    payload=json.dumps({"id": "x", "type": "recording.created", "user_id": hook.user_id,
                                        "data": {}}),
                    status=status,
                    next_retry_at=datetime.utcnow() if status in ("pending", "failed") else None,
                    attempt_count=1 if status == "failed" else 0,
                    error_message="previous failure" if status == "failed" else None,
                )
                db.session.add(delivery)
                db.session.flush()
                rows[(key, status)] = delivery.id
        db.session.commit()

    _remove(directory, uid_attr)
    assert _run(uid, keep)["disabled"] == 1

    with app.app_context():
        def state(row_id):
            db.session.expire_all()
            row = db.session.get(WebhookDelivery, row_id)
            return row.status, row.next_retry_at, row.error_message

        for status in ("pending", "failed"):
            got = state(rows[("off", status)])
            assert (got[0], got[1]) == ("refused", None)
            assert got[2].startswith("refused:") and "directory" in got[2]
        assert state(rows[("off", "success")]) == ("success", None, None)
        assert state(rows[("off", "permanent_failure")]) == ("permanent_failure", None, None)
        assert state(rows[("off", "refused")]) == ("refused", None, None)
        for status in statuses:
            assert state(rows[("keep", status)])[0] == status
        for key in ("off", "keep"):
            assert db.session.get(Webhook, hook_ids[key]).enabled is True


def _set_flags(directory, uid_attr, value):
    directory.server.dit[_dn(uid_attr)]["userAccountControl"] = [str(value).encode()]


def test_an_account_disabled_in_active_directory_is_turned_off_and_on(directory):
    attr, uid = _member(directory, userAccountControl="512")
    _keep_attr, keep = _member(directory, userAccountControl="512")
    plain = _with_access(uid)
    client = _session_client(uid)
    with app.app_context():
        start = max_id()
    _set_flags(directory, attr, 514)
    assert _run(uid, keep)["disabled"] == 1
    assert not _signed_in(client) and _with_token(plain) == 401
    with app.app_context():
        assert [r.details for r in rows_after(start, event="auth.ldap.disabled")] == [{"reason": "disabled"}]
    _set_flags(directory, attr, 512)
    assert _run(uid, keep)["enabled"] == 1
    assert _with_token(plain) == 200


# A locked account, an expired password, a password that never expires, no value, no number
@pytest.mark.parametrize("flags", ["528", "8389120", "66048", None, "unknown"])
def test_other_account_flags_turn_nothing_off(directory, flags):
    _attr, uid = _member(directory, userAccountControl=flags)
    _keep_attr, keep = _member(directory)
    assert _run(uid, keep)["disabled"] == 0


def test_nothing_changes_when_every_account_looks_disabled(directory):
    made = [_member(directory, userAccountControl="514") for _ in range(2)]
    assert _run(*[uid for _attr, uid in made]) == {"skipped": "all_refused"}


def test_the_account_flags_are_asked_for(monkeypatch):
    cfg = ldap_signin.get_ldap_config()
    assert ldap_signin.Directory(cfg)._attributes().count("userAccountControl") == 1


def test_tokens_stay_refused_without_ldap_until_the_next_sign_in(directory, monkeypatch):
    from src.auth.ldap_sync import forget_mark
    uid, plain = _turned_off(directory)
    with app.app_context():
        forget_mark(db.session.get(User, uid))     # LDAP is on: nothing changes
    assert get_user(uid).directory_disabled_at is not None
    monkeypatch.setenv("LDAP_ENABLED", "false")
    assert _with_token(plain) == 401
    with app.app_context():
        db.session.get(User, uid).password = bcrypt.generate_password_hash("Local-Pass-83!").decode()
        db.session.commit()
        email = db.session.get(User, uid).email
    assert app.test_client().post("/login", data={"email": email, "password": "Local-Pass-83!"}).status_code == 302
    assert get_user(uid).directory_disabled_at is None
    assert _with_token(plain) == 200


def test_the_user_list_of_administrators_names_turned_off_accounts(directory):
    uid, _plain = _turned_off(directory)
    admin = _session_client(_local(is_admin=True))
    on = _local()
    for account, off in ((uid, True), (on, False)):
        # By name: the database of a full run has more accounts than one page
        rows = admin.get("/admin/users", query_string={"search": get_user(account).username}).get_json()["users"]
        assert [(r["id"], r["directory_disabled"]) for r in rows] == [(account, off)]


def test_a_turned_off_account_cannot_sign_in_through_sso(directory):
    from src.auth.sso import create_or_update_sso_user
    uid_attr, uid = _member(directory)
    _keep_attr, keep = _member(directory)
    with app.app_context():
        user = db.session.get(User, uid)
        user.sso_subject = f"dsync-{uuid.uuid4().hex}"
        subject = user.sso_subject
        db.session.commit()
    _remove(directory, uid_attr)
    assert _run(uid, keep)["disabled"] == 1
    with app.test_request_context():
        with pytest.raises(PermissionError):
            create_or_update_sso_user({"sub": subject, "email": get_user(uid).email, "email_verified": True})


def test_a_turned_off_account_is_not_linked_to_sso_by_email(directory):
    from src.auth.sso import create_or_update_sso_user
    uid_attr, uid = _member(directory)
    _keep_attr, keep = _member(directory)
    _remove(directory, uid_attr)
    assert _run(uid, keep)["disabled"] == 1
    subject = f"dsync-{uuid.uuid4().hex}"
    with app.test_request_context():
        with pytest.raises(PermissionError):
            create_or_update_sso_user({"sub": subject, "email": get_user(uid).email, "email_verified": True})
    assert get_user(uid).sso_subject is None


def test_find_id_of_an_active_directory_guid(monkeypatch):
    seen = []

    class Connection:
        result = {"result": 0}
        response = []

        def search(self, base, search_filter, **kwargs):
            seen.append(search_filter)

    cfg = {**ldap_signin.get_ldap_config(), "id_attribute": "objectGUID", "user_base": PEOPLE}
    directory = ldap_signin.Directory(cfg)
    directory.connection = Connection()
    guid = "0b3f2c1e-7a55-4d0e-9c0a-2f1f6c1d9e11"
    assert directory.find_id(guid) is None
    assert seen == ["(objectGUID=" + "".join(f"\\{b:02x}" for b in uuid.UUID(guid).bytes_le) + ")"]
    assert directory.find_id("not-a-guid") is None
    Connection.result = {"result": 1, "description": "operationsError"}
    with pytest.raises(ldap_signin.LdapUnavailable):
        directory.find_id(guid)


def _set_expiry(directory, uid_attr, value):
    directory.server.dit[_dn(uid_attr)]["accountExpires"] = [str(value).encode()]


def _filetime(**delta):
    from datetime import datetime, timedelta
    return int((datetime.utcnow() + timedelta(**delta) - datetime(1601, 1, 1)).total_seconds()) * 10 ** 7


def test_an_account_past_its_expiry_date_is_turned_off_and_on(directory):
    attr, uid = _member(directory, accountExpires=str(_filetime(days=1)))
    _keep_attr, keep = _member(directory, accountExpires="9223372036854775807")
    plain = _with_access(uid)
    client = _session_client(uid)
    assert _run(uid, keep)["disabled"] == 0
    with app.app_context():
        start = max_id()
    _set_expiry(directory, attr, _filetime(minutes=-1))
    assert _run(uid, keep)["disabled"] == 1
    assert not _signed_in(client) and _with_token(plain) == 401
    with app.app_context():
        assert [r.details for r in rows_after(start, event="auth.ldap.disabled")] == [{"reason": "expired"}]
    _set_expiry(directory, attr, _filetime(days=30))
    assert _run(uid, keep)["enabled"] == 1
    assert _with_token(plain) == 200


# Never (both forms), a date past year 9999, a negative value, no value, no number
@pytest.mark.parametrize("value", ["0", "9223372036854775807", "9000000000000000000", "-1", None, "unknown"])
def test_an_account_without_an_expiry_date_stays_on(directory, value):
    _attr, uid = _member(directory, accountExpires=value)
    _keep_attr, keep = _member(directory)
    assert _run(uid, keep)["disabled"] == 0


def test_the_expiry_date_is_asked_for():
    cfg = ldap_signin.get_ldap_config()
    assert ldap_signin.Directory(cfg)._attributes().count("accountExpires") == 1


@pytest.mark.parametrize("failing", ["_update_profile", "sync_admin"])
def test_an_account_is_turned_off_when_its_update_fails(directory, monkeypatch, failing):
    attr, uid = _member(directory)
    _keep_attr, keep = _member(directory)
    plain = _with_access(uid)

    def fail(*_args, **_kwargs):
        raise ValueError("cannot be stored")

    monkeypatch.setattr(ldap_signin, failing, fail)
    _set_flags(directory, attr, 514)
    assert _run(uid, keep)["disabled"] == 1
    assert _with_token(plain) == 401


def test_a_nul_character_in_a_name_is_left_out(directory):
    attr, uid = _member(directory)
    _keep_attr, keep = _member(directory)
    directory.server.dit[_dn(attr)]["cn"] = [b"New\x00 Name"]
    _run(uid, keep)
    assert get_user(uid).name == "New Name"
