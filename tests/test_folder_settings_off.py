"""A folder's settings apply to the recordings in it only while folders are on.

Every setting a folder gives the recordings in it is listed here and read
through the function that applies it, with the admin setting enable_folders
on and off: the summary prompt (resolved and offered in the Regenerate
summary dialog), the title instructions, the naming template, the export
template and the transcription defaults (resolved for a recording and
filled in when a live session is finalized). While folders are off, the
recording keeps its folder_id, so the settings apply again when folders are
turned back on. All of these, and the folder name in the context of a
summary request, read the folder through
src.services.folder_assign.effective_folder; tests/test_folder_assign_owner.py
fails on a read outside it.

While folders are off, the folder itself is hidden as well: the recording
JSON of the web app and of API v1 names no folder, and the Ambrose labels,
folder paths and folder filters leave it out.

SHARED-DB: the user, folder, templates and recording are removed afterwards.
"""
import os
import sys
import uuid
from contextlib import contextmanager

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import ExportTemplate, Folder, NamingTemplate, Recording, SystemSetting, User

FOLDER_SETTINGS = {
    "custom_prompt": "FOLDER SUMMARY PROMPT",
    "title_prompt": "FOLDER TITLE INSTRUCTIONS",
    "default_language": "de",
    "default_min_speakers": 3,
    "default_max_speakers": 4,
    "default_hotwords": "folderword",
    "default_initial_prompt": "FOLDER INITIAL PROMPT",
}


@pytest.fixture
def world():
    with app.app_context():
        previous = SystemSetting.get_setting("enable_folders", False)
        s = uuid.uuid4().hex[:8]
        user = User(username=f"fso_{s}", email=f"fso_{s}@local.test", password="x")
        db.session.add(user)
        db.session.commit()
        naming = NamingTemplate(user_id=user.id, name=f"n-{s}", template="FOLDER NAME {{date}}")
        export = ExportTemplate(user_id=user.id, name=f"e-{s}", template="FOLDER EXPORT")
        db.session.add_all([naming, export])
        db.session.commit()
        folder = Folder(name=f"fso-{s}", user_id=user.id, naming_template_id=naming.id,
                        export_template_id=export.id, **FOLDER_SETTINGS)
        db.session.add(folder)
        db.session.commit()
        rec = Recording(user_id=user.id, title="r", status="COMPLETED", original_filename="r.wav",
                        folder_id=folder.id)
        db.session.add(rec)
        db.session.commit()
        ids = dict(user=user.id, folder=folder.id, rec=rec.id, naming=naming.id, export=export.id)
        yield ids
        db.session.rollback()
        SystemSetting.set_setting("enable_folders", "true" if previous else "false", setting_type="boolean")
        Recording.query.filter_by(id=ids["rec"]).delete()
        Folder.query.filter_by(id=ids["folder"]).delete()
        NamingTemplate.query.filter_by(id=ids["naming"]).delete()
        ExportTemplate.query.filter_by(id=ids["export"]).delete()
        User.query.filter_by(id=ids["user"]).delete()
        db.session.commit()


@contextmanager
def folders_on():
    """enable_folders on for the block, as an admin sets it; restored afterwards."""
    previous = SystemSetting.get_setting("enable_folders", False)
    SystemSetting.set_setting("enable_folders", "true", setting_type="boolean")
    try:
        yield
    finally:
        SystemSetting.set_setting("enable_folders", "true" if previous else "false", setting_type="boolean")


def _folders(on):
    SystemSetting.set_setting("enable_folders", "true" if on else "false", setting_type="boolean")


def _rec(w):
    db.session.expire_all()
    return db.session.get(Recording, w["rec"])


ON_OFF = pytest.mark.parametrize("on", [True, False], ids=["folders_on", "folders_off"])


@ON_OFF
def test_effective_folder(world, on):
    from src.services.folder_assign import effective_folder
    _folders(on)
    rec = _rec(world)
    assert (effective_folder(rec) is not None) == on
    # The folder stays stored while folders are off
    assert rec.folder_id == world["folder"]


@ON_OFF
def test_summary_prompt(world, on):
    from src.tasks.processing import resolve_summary_prompt_detail
    _folders(on)
    prompt, source, _ = resolve_summary_prompt_detail(_rec(world))
    assert (source == "folder") == on
    assert (prompt == FOLDER_SETTINGS["custom_prompt"]) == on


@ON_OFF
def test_summary_prompt_offered_in_the_regenerate_dialog(world, on):
    from src.services.summary_prompt import describe_summary_prompt
    _folders(on)
    rec = _rec(world)
    described = describe_summary_prompt(rec, db.session.get(User, world["user"]))
    kinds = [o["kind"] for o in described["start_from"]]
    assert ("folder" in kinds) == on
    assert (described["source"] == "folder") == on


@ON_OFF
def test_title_instructions(world, on):
    from src.tasks.processing import resolve_title_instructions
    _folders(on)
    instructions, source = resolve_title_instructions(_rec(world))
    assert (source == "folder") == on
    assert (instructions == FOLDER_SETTINGS["title_prompt"]) == on


@ON_OFF
def test_naming_template(world, on):
    from src.services.titling import resolve_naming_template
    _folders(on)
    template, source = resolve_naming_template(_rec(world))
    assert (source == "folder") == on
    assert (template is not None and template.id == world["naming"]) == on


@ON_OFF
def test_export_template(world, on):
    from src.file_exporter import get_user_export_template
    _folders(on)
    template = get_user_export_template(db.session.get(User, world["user"]), _rec(world))
    assert (template is not None and template.id == world["export"]) == on


@ON_OFF
def test_transcription_defaults(world, on):
    from src.services.transcription_defaults import resolve_transcription_params
    _folders(on)
    params = resolve_transcription_params(_rec(world), {})
    from_folder = {
        "language": FOLDER_SETTINGS["default_language"],
        "min_speakers": FOLDER_SETTINGS["default_min_speakers"],
        "max_speakers": FOLDER_SETTINGS["default_max_speakers"],
        "hotwords": FOLDER_SETTINGS["default_hotwords"],
        "initial_prompt": FOLDER_SETTINGS["default_initial_prompt"],
    }
    for key, value in from_folder.items():
        assert (params[key] == value) == on, (key, params[key])


@ON_OFF
def test_live_session_finalize_defaults(world, on):
    from src.services.recording_stitch import _apply_finalize_metadata
    _folders(on)
    metadata = _apply_finalize_metadata(_rec(world), {})
    db.session.rollback()
    assert (metadata.get("language") == FOLDER_SETTINGS["default_language"]) == on
    assert (metadata.get("hotwords") == FOLDER_SETTINGS["default_hotwords"]) == on
    assert (metadata.get("initial_prompt") == FOLDER_SETTINGS["default_initial_prompt"]) == on


def test_settings_apply_again_when_folders_are_turned_back_on(world):
    from src.tasks.processing import resolve_summary_prompt_detail
    _folders(False)
    assert resolve_summary_prompt_detail(_rec(world))[1] != "folder"
    _folders(True)
    assert resolve_summary_prompt_detail(_rec(world))[1] == "folder"


# --- The folder itself is hidden while folders are off ------------------------

@ON_OFF
def test_recording_json_names_the_folder_only_while_folders_are_on(world, on):
    from tests.test_folder_group_shares import _client
    _folders(on)
    client = _client(db.session.get(User, world["user"]))
    detail = client.get(f"/api/recordings/{world['rec']}").get_json()
    listed = next(r for r in client.get("/api/recordings").get_json()["recordings"] if r["id"] == world["rec"])
    v1 = client.get(f"/api/v1/recordings/{world['rec']}").get_json()
    for body in (detail, listed, v1):
        assert (body["folder_id"] == world["folder"]) == on
        assert (body["folder"] is not None) == on
    # The folder stays stored
    assert _rec(world).folder_id == world["folder"]


@ON_OFF
def test_ambrose_labels_and_filters_name_the_folder_only_while_folders_are_on(world, on):
    from src.services.assistant_events import checked_filters
    from src.services.library_labels import LibraryLabels, filter_label_names
    _folders(on)
    labels = LibraryLabels(world["user"], [world["rec"]])
    assert (labels.folder_path_of(world["rec"]) is not None) == on
    assert bool(labels.folder_paths_in_use()) == on
    folder_name = db.session.get(Folder, world["folder"]).name
    assert (labels.match_folder(folder_name) == {world["rec"]}) == on
    assert (filter_label_names(world["user"], [world["rec"]], None, [world["folder"]])[1] != []) == on
    assert (checked_filters({"filter_folders": [world["folder"]]})["filter_folders"] == [world["folder"]]) == on
