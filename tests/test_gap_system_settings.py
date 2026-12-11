"""Hot setting answers that no test read (src/utils/system_settings.py).

A mutation run found them: a number setting (FLOAT) saved by the admin and
read back, a number or a blank switch an older version stored as text, the
code of each refusal of the admin save, the refusal of a setting declared
not editable, where a value comes from (saved, .env or the default), and
the row a cleared setting leaves.

SHARED-DB: every test puts back the rows it touched and removes its user.
"""

import dataclasses
import uuid

import pytest

from src.app import app, db
from src.models import SystemSetting, User
from src.utils import system_settings

app.config["WTF_CSRF_ENABLED"] = False

TOUCHED = ("llm_connect_timeout", "session_idle_timeout_minutes", "enable_public_sharing", "user_search_scope",
           "max_concurrent_uploads", "registration_allowed_domains")


@pytest.fixture(autouse=True)
def rows(monkeypatch):
    """Each touched setting starts without a saved value and without .env; its row is put back."""
    for key in TOUCHED:
        s = system_settings.setting(key)
        for name in (s.env,) + s.env_aliases:
            monkeypatch.delenv(name, raising=False)
    with app.app_context():
        saved = {row.key: (row.value, row.setting_type, row.description)
                 for row in SystemSetting.query.filter(SystemSetting.key.in_(TOUCHED)).all()}
        for key in TOUCHED:
            system_settings.save(key, None)
    yield
    with app.app_context():
        db.session.rollback()
        for key in TOUCHED:
            row = SystemSetting.query.filter_by(key=key).first()
            if key in saved:
                row.value, row.setting_type, row.description = saved[key]
            elif row is not None:
                db.session.delete(row)
        db.session.commit()


@pytest.fixture
def admin():
    with app.app_context():
        suffix = uuid.uuid4().hex[:8]
        user = User(username=f"gh_{suffix}", email=f"gh_{suffix}@local.test", password="x", is_admin=True,
                    ui_language="en")
        db.session.add(user)
        db.session.commit()
        user_id = user.id
    client = app.test_client()
    with client.session_transaction() as s:
        s["_user_id"] = str(user_id)
        s["_fresh"] = True
    yield client
    with app.app_context():
        db.session.delete(db.session.get(User, user_id))
        db.session.commit()


def _save(client, key, value, **more):
    return client.post("/admin/settings", json={"key": key, "value": value, **more})


def _read(fn):
    """A read in a fresh app context, as each request has its own."""
    with app.app_context():
        return fn()


def _get(key):
    return _read(lambda: system_settings.get(key))


def _row(key):
    with app.app_context():
        row = SystemSetting.query.filter_by(key=key).first()
        return row.value, row.setting_type, row.description


# --- a number -----------------------------------------------------------------

@pytest.mark.parametrize("raw,stored,value", [("12.5", "12.5", 12.5), (" 2.5 ", "2.5", 2.5), (7, "7", 7.0)])
def test_a_saved_number_is_stored_as_typed_and_read_as_a_number(admin, raw, stored, value):
    assert _get("llm_connect_timeout") == 30.0
    resp = _save(admin, "llm_connect_timeout", raw)
    assert resp.status_code == 200, resp.get_json()
    assert _row("llm_connect_timeout")[:2] == (stored, "float")
    got = _get("llm_connect_timeout")
    assert got == value and isinstance(got, float)


@pytest.mark.parametrize("key,text,env,value", [
    ("llm_connect_timeout", " 12.5 ", {}, 12.5),
    # A blank is no value: the default (on) applies, not off
    ("enable_public_sharing", "  ", {}, True),
    # ... and .env applies, not an empty text
    ("registration_allowed_domains", "  ", {"REGISTRATION_ALLOWED_DOMAINS": "example.com"}, "example.com"),
])
def test_a_value_an_older_version_stored_as_text_is_read_by_the_declared_type(monkeypatch, key, text, env, value):
    for name, env_value in env.items():
        monkeypatch.setenv(name, env_value)
    with app.app_context():
        SystemSetting.set_setting(key, text, None, "string")
    assert _get(key) == value


# --- refusals of the admin save ---------------------------------------------------

@pytest.mark.parametrize("key,value,code", [
    ("enable_public_sharing", "maybe", "invalid_boolean_value"),
    ("session_idle_timeout_minutes", "ten", "invalid_integer_value"),
    ("session_idle_timeout_minutes", True, "invalid_integer_value"),
    ("llm_connect_timeout", "fast", "invalid_number_value"),
    ("llm_connect_timeout", True, "invalid_number_value"),
    ("user_search_scope", "everybody", "invalid_user_search_scope"),
])
def test_the_admin_save_names_the_reason_of_a_refusal_and_saves_nothing(admin, key, value, code):
    resp = _save(admin, key, value)
    assert resp.status_code == 400 and resp.get_json()["code"] == code
    assert _row(key)[0] is None
    if code == "invalid_user_search_scope":
        assert resp.get_json()["error"] == "Invalid user search scope. Must be one of: everyone, groups, exact"


def test_a_setting_declared_not_editable_is_refused_by_the_admin_save(admin, monkeypatch):
    locked = dataclasses.replace(system_settings.BY_KEY["max_concurrent_uploads"], editable=False)
    monkeypatch.setattr(system_settings, "BY_KEY", {**system_settings.BY_KEY, locked.key: locked})
    resp = _save(admin, "max_concurrent_uploads", "4")
    assert resp.status_code == 400 and resp.get_json()["code"] == "setting_not_editable"
    assert _row("max_concurrent_uploads")[0] is None


# --- where a value comes from --------------------------------------------------------

def test_the_source_of_a_value_is_the_saved_value_then_env_then_the_default(monkeypatch):
    key = "session_idle_timeout_minutes"
    assert _read(lambda: system_settings.source(key)) == "default"
    monkeypatch.setenv("SESSION_IDLE_TIMEOUT_MINUTES", "45")
    assert _read(lambda: system_settings.source(key)) == "env"
    with app.app_context():
        system_settings.save(key, "15")
    assert _read(lambda: system_settings.source(key)) == "setting"
    assert _get(key) == 15


# --- the row of a cleared setting ------------------------------------------------------

def test_clearing_a_setting_keeps_the_given_description_and_restores_the_declared_type(admin):
    key = "session_idle_timeout_minutes"
    with app.app_context():
        # A row an earlier version stored with the wrong type
        SystemSetting.set_setting(key, "15", "old text", "string")
    resp = _save(admin, key, "", description="Minutes before an idle session ends", setting_type="string")
    assert resp.status_code == 200, resp.get_json()
    assert _row(key) == (None, "integer", "Minutes before an idle session ends")
