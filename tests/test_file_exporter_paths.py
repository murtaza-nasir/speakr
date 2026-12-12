"""Content and file handling of the automatic export (src/file_exporter.py).

Covered here, on rows and on files in a temporary export directory:
the export template language (conditionals, labels, variables), the text of an
export made from a custom template and from the default format, the duration
text, the cases in which export_recording writes no file, the move of a legacy
file to a new name on the first export, the lookup of the export file of a
deleted recording (row still present, owner unknown, rename refused),
the renaming of exports under a new filename template when a name is unchanged
or already taken on disk, the id suffix on a name of full length, and the
creation of the export directory at startup.

The names of exports and the delete setting have their own files
(test_export_filename_template.py, test_export_deleted_with_recording.py).

SHARED-DB: users, recordings, tags and templates made here are removed
afterwards. Files go to a temporary directory.
"""

import json
import os
import shutil
import tempfile
import uuid
from datetime import datetime
from unittest.mock import patch

import pytest
from werkzeug.utils import secure_filename

from src import file_exporter as fe
from src.app import app, db
from src.models import ExportTemplate, Recording, RecordingTag, Tag, User

FOOTER = "\n\n---\n\n*Generated with [Speakr](https://github.com/learnedmachine/speakr)*\n"
LABELS = {"summary": "Zusammenfassung"}


@pytest.fixture
def world():
    """A user in UTC, an export directory, and helpers; all removed afterwards."""
    tmpdir = tempfile.mkdtemp(prefix="speakr_export_paths_")
    with app.app_context():
        s = uuid.uuid4().hex[:8]
        user = User(username=f"fep_{s}", email=f"fep_{s}@local.test", password="x", timezone="UTC")
        db.session.add(user)
        db.session.commit()
        uid = user.id
        user_dir = os.path.join(tmpdir, secure_filename(user.username))

        def recording(**fields):
            fields.setdefault("title", "Budget review")
            fields.setdefault("status", "COMPLETED")
            fields.setdefault("original_filename", "budget.mp3")
            fields.setdefault("audio_path", "local://recordings/budget.mp3")
            rec = Recording(user_id=uid, **fields)
            db.session.add(rec)
            db.session.commit()
            return rec

        def tag(rec, name, order):
            t = Tag(name=name, user_id=uid)
            db.session.add(t)
            db.session.commit()
            db.session.add(RecordingTag(recording_id=rec.id, tag_id=t.id, order=order))
            db.session.commit()

        def template(text):
            db.session.add(ExportTemplate(user_id=uid, name="t", template=text, is_default=True))
            db.session.commit()

        def write(name, text="old export"):
            os.makedirs(user_dir, exist_ok=True)
            path = os.path.join(user_dir, name)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            return path

        with patch.object(fe, "ENABLE_AUTO_EXPORT", True), \
             patch.object(fe, "AUTO_EXPORT_DIR", tmpdir), \
             patch.object(fe, "AUTO_EXPORT_TRANSCRIPTION", True), \
             patch.object(fe, "AUTO_EXPORT_SUMMARY", True):
            yield dict(user=user, uid=uid, base=tmpdir, dir=user_dir, recording=recording, tag=tag,
                       template=template, write=write)

        db.session.rollback()
        rec_ids = [r.id for r in Recording.query.filter_by(user_id=uid)]
        if rec_ids:
            RecordingTag.query.filter(RecordingTag.recording_id.in_(rec_ids)).delete(synchronize_session=False)
        Tag.query.filter_by(user_id=uid).delete()
        ExportTemplate.query.filter_by(user_id=uid).delete()
        Recording.query.filter_by(user_id=uid).delete()
        User.query.filter_by(id=uid).delete()
        db.session.commit()
    shutil.rmtree(tmpdir, ignore_errors=True)


def files(world):
    return sorted(os.listdir(world["dir"])) if os.path.isdir(world["dir"]) else []


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


# --------------------------------------------------------------------------- #
# Template language and duration text
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("template,context,expected", [
    ("A{{#if summary}} S={{summary}}{{/if}} Z", {"summary": "short"}, "A S=short Z"),
    ("A{{#if summary}} S={{summary}}{{/if}} Z", {"summary": ""}, "A Z"),
    ("A{{#if unknown}} hidden{{/if}} Z", {}, "A Z"),
    ("{{#if a}}one\ntwo{{/if}}|{{#if b}}three{{/if}}", {"a": "x", "b": ""}, "one\ntwo|"),
    ("{{#if a}}first{{/if}} mid {{#if a}}second{{/if}}", {"a": "x"}, "first mid second"),
    ("## {{label.summary}}", {}, "## Zusammenfassung"),
    ("## {{label.nosuchlabel}}", {}, "## nosuchlabel"),
    ("{{title}} / {{title}} / {{notes}}.", {"title": "Budget", "notes": None}, "Budget / Budget / ."),
    ("{{title}} {{other}}", {"title": "Budget"}, "Budget {{other}}"),
])
def test_an_export_template_is_rendered_with_its_conditionals_labels_and_variables(template, context, expected):
    assert fe.render_export_template(template, context, LABELS) == expected


@pytest.mark.parametrize("seconds,expected", [
    (None, ""), (0, ""), (45, "45s"), (60, "1m 0s"), (125, "2m 5s"), (3600, "1h 0m 0s"), (3725, "1h 2m 5s"),
])
def test_a_duration_is_written_in_hours_minutes_and_seconds(seconds, expected):
    assert fe.format_duration(seconds) == expected


# --------------------------------------------------------------------------- #
# Text of an export
# --------------------------------------------------------------------------- #

FULL = dict(
    title="Budget review", meeting_date=datetime(2026, 3, 5, 14, 30), created_at=datetime(2026, 3, 6, 9, 5),
    file_size=1536, participants="Ana, Ben", transcription_duration_seconds=125,
    summarization_duration_seconds=7, notes="Bring the forecast.", summary="Costs fell.",
    transcription=json.dumps([{"speaker": "Ana", "sentence": "Costs fell by a tenth."}]),
)

TEMPLATE = (
    "T={{title}}|D={{meeting_date}}|C={{created_at}}|F={{original_filename}}|Z={{file_size}}|"
    "P={{participants}}|G={{tags}}|TD={{transcription_duration}}|SD={{summarization_duration}}|"
    "N={{notes}}|S={{summary}}|X={{transcription}}"
)


def test_an_export_from_a_custom_template_has_every_field_of_the_recording(world):
    rec = world["recording"](**FULL)
    world["tag"](rec, "finance", 0)
    world["tag"](rec, "q1", 1)
    world["template"](TEMPLATE)

    text = fe.generate_markdown_content(rec, world["user"])

    assert text == (
        "T=Budget review|D=March 05, 2026|C=March 06, 2026 at 09:05 AM|F=budget.mp3|Z=1.5 KB|"
        "P=Ana, Ben|G=finance, q1|TD=2m 5s|SD=7s|"
        "N=Bring the forecast.|S=Costs fell.|X=[Ana]: Costs fell by a tenth." + FOOTER
    )


def test_an_export_from_a_custom_template_leaves_empty_fields_blank(world):
    rec = world["recording"](title=None, original_filename=None, created_at=datetime(2026, 3, 6, 9, 5))
    world["template"](TEMPLATE + "{{#if summary}}|has summary{{/if}}")

    text = fe.generate_markdown_content(rec, world["user"])

    assert text == f"T=Recording {rec.id}|D=|C=March 06, 2026 at 09:05 AM|F=|Z=|P=|G=|TD=|SD=|N=|S=|X=" + FOOTER


@pytest.mark.parametrize("transcription,summary,expected", [
    (False, True, "N=Bring the forecast.|S=Costs fell.|X="),
    (True, False, "N=|S=|X=[Ana]: Costs fell by a tenth."),
])
def test_a_custom_template_export_omits_the_parts_that_are_switched_off(world, transcription, summary, expected):
    rec = world["recording"](**FULL)
    world["template"]("N={{notes}}|S={{summary}}|X={{transcription}}")

    text = fe.generate_markdown_content(rec, world["user"], include_transcription=transcription,
                                        include_summary=summary)

    assert text == expected + FOOTER


def test_the_default_export_lists_the_metadata_notes_summary_and_transcript(world):
    rec = world["recording"](**FULL)
    world["tag"](rec, "finance", 0)
    world["tag"](rec, "q1", 1)

    text = fe.generate_markdown_content(rec, world["user"])

    assert text == "\n".join([
        "# Budget review", "",
        "## Metadata", "",
        "- **Date:** March 05, 2026",
        "- **Created:** March 06, 2026 at 09:05 AM",
        "- **Original file:** budget.mp3",
        "- **File size:** 1.5 KB",
        "- **Participants:** Ana, Ben",
        "- **Tags:** finance, q1",
        "- **Transcription time:** 2m 5s",
        "- **Summarization time:** 7s",
        "",
        "## Notes", "", "Bring the forecast.", "",
        "## Summary", "", "Costs fell.", "",
        "## Transcript", "", "[Ana]: Costs fell by a tenth.", "",
        "---", "",
        "*Generated with [Speakr](https://github.com/learnedmachine/speakr)*", "",
    ])


def test_the_default_export_of_a_bare_recording_has_no_empty_metadata_lines_or_sections(world):
    rec = world["recording"](title=None, original_filename=None, created_at=datetime(2026, 3, 6, 9, 5))

    text = fe.generate_markdown_content(rec, world["user"])

    assert text == "\n".join([
        f"# Recording {rec.id}", "", "## Metadata", "", "- **Created:** March 06, 2026 at 09:05 AM", "",
        "---", "", "*Generated with [Speakr](https://github.com/learnedmachine/speakr)*", "",
    ])


@pytest.mark.parametrize("transcription,summary,present,absent", [
    (False, True, "## Summary\n\nCosts fell.", "Costs fell by a tenth."),
    (True, False, "## Transcript\n\n[Ana]: Costs fell by a tenth.", "Costs fell."),
])
def test_the_default_export_omits_the_part_that_is_switched_off(world, transcription, summary, present, absent):
    rec = world["recording"](**FULL)

    text = fe.generate_markdown_content(rec, world["user"], include_transcription=transcription,
                                        include_summary=summary)

    assert present in text
    assert absent not in text


def test_the_default_export_uses_the_labels_of_the_users_language(world):
    world["user"].ui_language = "de"
    db.session.commit()
    rec = world["recording"](summary="Die Kosten sanken.", meeting_date=datetime(2026, 3, 5, 14, 30))

    text = fe.generate_markdown_content(rec, world["user"])

    assert "## Metadaten" in text
    assert "- **Datum:** 05. März 2026" in text
    assert "## Zusammenfassung\n\nDie Kosten sanken." in text
    assert "*Erstellt mit [Speakr](https://github.com/learnedmachine/speakr)*" in text


# --------------------------------------------------------------------------- #
# export_recording
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("fields,export_transcription,export_summary", [
    (dict(transcription="words", summary="short"), False, False),   # nothing is selected for export
    (dict(transcription=None, summary=None), True, True),           # nothing to export yet
    (dict(transcription="words", summary=None), False, True),       # only the part that is switched off
    (dict(transcription=None, summary="short"), True, False),
])
def test_no_file_is_written_when_there_is_nothing_to_export(world, fields, export_transcription, export_summary):
    rec = world["recording"](**fields)
    with patch.object(fe, "AUTO_EXPORT_TRANSCRIPTION", export_transcription), \
         patch.object(fe, "AUTO_EXPORT_SUMMARY", export_summary):
        assert fe.export_recording(rec.id) is None
    assert files(world) == []
    db.session.expire_all()
    assert db.session.get(Recording, rec.id).export_filename is None


@pytest.mark.parametrize("export_transcription,export_summary,expected,absent", [
    (True, False, "## Transcript\n\nwords spoken", "short version"),
    (False, True, "## Summary\n\nshort version", "words spoken"),
])
def test_the_exported_file_has_only_the_selected_parts(world, export_transcription, export_summary, expected, absent):
    rec = world["recording"](transcription="words spoken", summary="short version")
    with patch.object(fe, "AUTO_EXPORT_TRANSCRIPTION", export_transcription), \
         patch.object(fe, "AUTO_EXPORT_SUMMARY", export_summary):
        path = fe.export_recording(rec.id)
    assert path == os.path.join(world["dir"], f"recording_{rec.id}.md")
    text = read(path)
    assert expected in text
    assert absent not in text



def test_the_first_export_under_a_custom_name_replaces_the_legacy_file(world):
    world["user"].export_filename_template = "{{title}}"
    db.session.commit()
    rec = world["recording"](transcription="words spoken")
    world["write"](f"recording_{rec.id}.md")

    path = fe.export_recording(rec.id)

    assert path == os.path.join(world["dir"], "Budget review.md")
    assert files(world) == ["Budget review.md"]
    assert "words spoken" in read(path)
    db.session.expire_all()
    assert db.session.get(Recording, rec.id).export_filename == "Budget review"


def test_an_export_that_cannot_be_written_returns_nothing_instead_of_raising(world):
    rec = world["recording"](transcription="words spoken")
    blocker = os.path.join(world["base"], "not-a-directory")
    with open(blocker, "w") as f:
        f.write("x")
    with patch.object(fe, "AUTO_EXPORT_DIR", blocker):
        assert fe.export_recording(rec.id) is None


# --------------------------------------------------------------------------- #
# Export of a deleted recording
# --------------------------------------------------------------------------- #

def test_the_export_of_a_recording_whose_row_still_exists_is_marked_by_its_stored_name(world):
    rec = world["recording"](export_filename="Budget review")
    world["write"]("Budget review.md", "kept text")
    fe._deleted_export_names.pop(rec.id, None)

    new_path = fe.mark_export_as_deleted(rec.id)

    assert new_path == os.path.join(world["dir"], "[deleted]_Budget review.md")
    assert files(world) == ["[deleted]_Budget review.md"]
    assert read(new_path) == "kept text"


def test_only_the_owners_directory_is_searched_while_the_owner_is_known(world):
    rec = world["recording"]()
    other_dir = os.path.join(world["base"], "someone_else")
    os.makedirs(other_dir)
    with open(os.path.join(other_dir, f"recording_{rec.id}.md"), "w") as f:
        f.write("not this one")
    fe._deleted_export_names.pop(rec.id, None)

    assert fe.mark_export_as_deleted(rec.id) is None
    assert os.listdir(other_dir) == [f"recording_{rec.id}.md"]


@pytest.mark.parametrize("captured", [None, (2_000_000_001, "Old name")])
def test_every_user_directory_is_searched_when_the_owner_is_unknown(world, captured):
    gone = 2_000_000_000
    world["write"](f"recording_{gone}.md", "kept text")
    fe._deleted_export_names.pop(gone, None)
    if captured:
        fe._deleted_export_names[gone] = captured

    new_path = fe.mark_export_as_deleted(gone)

    assert new_path == os.path.join(world["dir"], f"[deleted]_recording_{gone}.md")
    assert files(world) == [f"[deleted]_recording_{gone}.md"]
    assert gone not in fe._deleted_export_names




def test_a_failed_rename_of_the_export_returns_nothing_instead_of_raising(world):
    rec = world["recording"](export_filename="Budget review")
    world["write"]("Budget review.md")
    os.makedirs(os.path.join(world["dir"], "[deleted]_Budget review.md", "in the way"))
    fe._deleted_export_names.pop(rec.id, None)

    assert fe.mark_export_as_deleted(rec.id) is None
    assert os.path.isfile(os.path.join(world["dir"], "Budget review.md"))


# --------------------------------------------------------------------------- #
# Renaming exports under a new filename template
# --------------------------------------------------------------------------- #

def test_applying_the_template_for_an_unknown_user_changes_nothing():
    assert fe.apply_filename_template_for_user(2_000_000_000) == {"renamed": 0, "skipped": 0, "errors": 0}


def test_an_unchanged_legacy_name_is_stored_on_the_recording(world):
    rec = world["recording"]()
    world["write"](f"recording_{rec.id}.md")

    result = fe.apply_filename_template_for_user(world["uid"])

    assert result == {"renamed": 0, "skipped": 1, "errors": 0}
    assert files(world) == [f"recording_{rec.id}.md"]
    db.session.expire_all()
    assert db.session.get(Recording, rec.id).export_filename == f"recording_{rec.id}"


@pytest.mark.parametrize("in_the_way", ["Budget review.md", "[deleted]_Budget review.md"])
def test_a_new_name_that_is_taken_on_disk_gets_the_recording_id(world, in_the_way):
    world["user"].export_filename_template = "{{title}}"
    db.session.commit()
    rec = world["recording"]()
    world["write"](f"recording_{rec.id}.md", "export of the recording")
    world["write"](in_the_way, "another file")

    result = fe.apply_filename_template_for_user(world["uid"])

    assert result == {"renamed": 1, "skipped": 0, "errors": 0}
    assert files(world) == sorted([in_the_way, f"Budget review_{rec.id}.md"])
    assert read(os.path.join(world["dir"], in_the_way)) == "another file"
    assert read(os.path.join(world["dir"], f"Budget review_{rec.id}.md")) == "export of the recording"
    db.session.expire_all()
    assert db.session.get(Recording, rec.id).export_filename == f"Budget review_{rec.id}"


def test_a_deleted_export_keeps_its_prefix_under_the_new_name(world):
    world["user"].export_filename_template = "{{title}}"
    db.session.commit()
    rec = world["recording"]()
    world["write"](f"[deleted]_recording_{rec.id}.md")

    result = fe.apply_filename_template_for_user(world["uid"])

    assert result == {"renamed": 1, "skipped": 0, "errors": 0}
    assert files(world) == ["[deleted]_Budget review.md"]


def test_the_id_suffix_fits_within_the_length_limit_of_a_name(world):
    world["user"].export_filename_template = "{{title}}"
    db.session.commit()
    long_title = "n" * fe.MAX_EXPORT_FILENAME_LENGTH
    world["recording"](title=long_title, export_filename=long_title)
    second = world["recording"](title=long_title)

    name = fe.render_export_filename(second, world["user"])

    suffix = f"_{second.id}"
    assert name == "n" * (fe.MAX_EXPORT_FILENAME_LENGTH - len(suffix)) + suffix


# --------------------------------------------------------------------------- #
# Startup
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("enabled", [True, False])
def test_the_export_directory_is_created_at_startup_only_while_export_is_on(world, enabled):
    target = os.path.join(world["base"], "nested", "exports")
    with patch.object(fe, "ENABLE_AUTO_EXPORT", enabled), patch.object(fe, "AUTO_EXPORT_DIR", target):
        fe.initialize_export_directory()
    assert os.path.isdir(target) is enabled
