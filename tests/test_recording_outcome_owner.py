"""A recording is set COMPLETED or FAILED in one place: src/services/recording_outcome.py.

mark_failed always stores a cleaned error message and mark_completed always
stores completed_at. The paths that set the final status themselves drifted:
a stitch and a cancel failed without a message or with the raw exception
text, and a cancel completed without completed_at. This test reads every
module under src/ and fails, outside the owning module, on:

- an assignment to `<x>.status` (also augmented and annotated) whose value
  names COMPLETED or FAILED, as a string or as a constant;
- an assignment to `<x>.status` of a value it cannot read (a variable, a
  call), except on `self` and the writes in ALLOWED;
- setattr(x, 'status', ...);
- a `status=` keyword naming COMPLETED or FAILED in a `Recording(...)` call;
- a bulk `query.update({...})` that sets `status` or `Recording.status` to
  COMPLETED or FAILED;
- SQL text that updates the status of the recording table.
"""
import ast
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
OWNER = os.path.join("src", "services", "recording_outcome.py")
TERMINAL = {"COMPLETED", "FAILED"}

# (relative path, line text stripped): writes of a computed value to the
# status of something that is not a recording. None today.
ALLOWED = set()

_SQL = re.compile(r"update\s+recording\s+set\b[^;]*\bstatus\b", re.IGNORECASE)


def _targets(node):
    if isinstance(node, ast.Assign):
        return node.targets
    if isinstance(node, (ast.AugAssign, ast.AnnAssign)):
        return [node.target]
    return []


def _flatten(target):
    if isinstance(target, (ast.Tuple, ast.List)):
        for item in target.elts:
            yield from _flatten(item)
    else:
        yield target


def _names_terminal(node):
    """True when the expression names COMPLETED or FAILED anywhere."""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and sub.value in TERMINAL:
            return True
        if isinstance(sub, ast.Name) and sub.id in TERMINAL:
            return True
        if isinstance(sub, ast.Attribute) and sub.attr in TERMINAL:
            return True
    return False


def _is_plain_status(node):
    """A constant status name that is not COMPLETED or FAILED."""
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value not in TERMINAL


def _writes(tree, lines):
    for node in ast.walk(tree):
        value = getattr(node, "value", None)
        for target in _targets(node):
            for t in _flatten(target):
                if not (isinstance(t, ast.Attribute) and t.attr == "status"):
                    continue
                if value is not None and _names_terminal(value):
                    yield node.lineno, "status set to COMPLETED or FAILED"
                elif value is not None and not _is_plain_status(value) \
                        and not (isinstance(t.value, ast.Name) and t.value.id == "self"):
                    yield node.lineno, f"status set to a computed value: {lines[node.lineno - 1].strip()}"
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and _SQL.search(node.value):
            yield node.lineno, "SQL update of the recording status"
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
        if name == "Recording" and any(k.arg == "status" and _names_terminal(k.value) for k in node.keywords):
            yield node.lineno, "Recording(status=COMPLETED/FAILED)"
        if name == "setattr" and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) \
                and node.args[1].value == "status":
            yield node.lineno, "setattr status"
        if name == "update" and node.args and isinstance(node.args[0], ast.Dict):
            for key, val in zip(node.args[0].keys, node.args[0].values):
                is_status = (isinstance(key, ast.Constant) and key.value == "status") or \
                    (isinstance(key, ast.Attribute) and key.attr == "status")
                if is_status and _names_terminal(val):
                    yield node.lineno, "bulk update of status to COMPLETED or FAILED"


def _modules():
    for dirpath, _dirs, files in os.walk(SRC):
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(dirpath, name)
                yield os.path.relpath(path, ROOT), path


def test_only_the_outcome_module_sets_a_recording_completed_or_failed():
    offenders, used = [], set()
    for rel, path in _modules():
        if rel == OWNER:
            continue
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        lines = source.splitlines()
        for lineno, what in _writes(ast.parse(source, filename=rel), lines):
            key = (rel, lines[lineno - 1].strip())
            if key in ALLOWED:
                used.add(key)
                continue
            offenders.append(f"{rel}:{lineno} {what}")
    assert not offenders, ("Set COMPLETED or FAILED with mark_completed / mark_failed "
                           "(src/services/recording_outcome.py):\n" + "\n".join(offenders))
    assert used == ALLOWED, f"ALLOWED lists writes that are gone: {sorted(ALLOWED - used)}"


def test_the_checker_catches_each_form():
    """Each form above is reported, so a change of the checker cannot pass every module."""
    source = "\n".join([
        "recording.status = 'FAILED'",
        "rec.status = 'COMPLETED' if ok else 'FAILED'",
        "recording.status = status",
        "setattr(recording, 'status', 'FAILED')",
        "Recording(user_id=1, status='COMPLETED')",
        "Recording.query.filter_by(id=1).update({'status': 'FAILED'})",
        "Recording.query.filter_by(id=1).update({Recording.status: FAILED})",
        "db.session.execute(text(\"UPDATE recording SET status = 'FAILED' WHERE id = 1\"))",
    ])
    found = list(_writes(ast.parse(source), source.splitlines()))
    assert sorted(line for line, _ in found) == list(range(1, 9)), found


def test_the_checker_leaves_other_statuses_alone():
    source = "\n".join([
        "recording.status = 'QUEUED'",
        "job.status = 'failed'",
        "self.status = status",
        "Recording.query.filter_by(id=1).update({'status': 'PENDING'})",
    ])
    assert list(_writes(ast.parse(source), source.splitlines())) == []
