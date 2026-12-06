"""A Recording row is built in one place: src/services/recording_create.py.

The upload pipeline, joined uploads, merges and live-session finalize once
each built their own Recording with their own defaults, and the defaults
drifted: the live-session placeholder had its own title rule, a joined
upload dropped the source of the upload, a merge did not mark its audio-only
output as audio only. This test reads every module under src/ and fails on
a call of Recording(...) outside the owning module, and on a
recording.created event sent outside its announce_created. Migrations are not
scanned: they build rows of their own schema.
"""
import ast
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
OWNER = os.path.join("src", "services", "recording_create.py")
SKIP_DIRS = {"migrations", "__pycache__"}


def _modules():
    for dirpath, dirs, files in os.walk(SRC):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, ROOT)
                with open(path, encoding="utf-8") as fh:
                    yield rel, ast.parse(fh.read(), filename=rel)


def _name(func):
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _calls(tree, name):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call) and _name(n.func) == name]


def test_only_the_recording_create_service_constructs_a_recording():
    offenders = [f"{rel}:{call.lineno}" for rel, tree in _modules() if rel != OWNER
                 for call in _calls(tree, "Recording")]
    assert not offenders, ("Create the recording with "
                           "src/services/recording_create.new_recording:\n" + "\n".join(offenders))


def test_the_owner_constructs_it_once():
    with open(os.path.join(ROOT, OWNER), encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    assert len(_calls(tree, "Recording")) == 1


def test_every_creation_site_uses_the_factory():
    """The creation paths named in the audit call new_recording."""
    callers = {rel for rel, tree in _modules() if _calls(tree, "new_recording")} - {OWNER}
    assert callers == {
        os.path.join("src", "services", "recording_ingestion.py"),
        os.path.join("src", "services", "upload_join.py"),
        os.path.join("src", "services", "recording_merge.py"),
        os.path.join("src", "api", "recording_sessions.py"),
        os.path.join("src", "services", "meeting_bots", "service.py"),
    }


def test_only_the_recording_create_service_announces_a_new_recording():
    """recording.created is sent by announce_created alone: no module calls
    emit_recording_created, or sends the event by name, outside the owner and
    the webhook dispatcher that defines the event."""
    # The dispatcher defines the event; the webhook model lists the event names.
    named_in = {os.path.join("src", "services", "webhook_dispatch.py"), os.path.join("src", "models", "webhook.py")}
    offenders = []
    for rel, tree in _modules():
        if rel == OWNER:
            continue
        offenders += [f"{rel}:{c.lineno} calls emit_recording_created"
                      for c in _calls(tree, "emit_recording_created")]
        if rel in named_in:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and node.value == "recording.created":
                offenders.append(f"{rel}:{node.lineno} names recording.created")
    assert not offenders, ("Announce it with "
                           "src/services/recording_create.announce_created:\n" + "\n".join(offenders))


def test_every_ingest_source_is_a_recording_source():
    """The processing_source each caller of the upload pipeline passes is one
    the factory accepts, so no upload path is refused at creation."""
    from src.services.recording_create import SOURCES
    passed = set()
    for rel, tree in _modules():
        for call in _calls(tree, "ingest_uploaded_recording"):
            for kw in call.keywords:
                if kw.arg == "processing_source":
                    assert isinstance(kw.value, ast.Constant), f"{rel}:{call.lineno} computes its source"
                    passed.add(kw.value.value)
    assert passed and passed <= SOURCES, passed - SOURCES
