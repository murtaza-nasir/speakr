"""A recording's folder is written in one place: src/services/folder_assign.py.

assign_folder sets folder_id and keeps the folder's shares in step (#515,
#582). A second place that writes the folder would put a recording in a
group folder without its shares, as the live-session finalize and the merge
did. This test reads every module under src/ and fails on a write of a
recording's folder outside the owning module:

- an assignment to `<x>.folder_id` or `<x>.folder` (also augmented and
  annotated assignments, and setattr(x, 'folder_id' / 'folder', ...));
- a `folder_id=` or `folder=` keyword in a `Recording(...)` call;
- a bulk `query.update({...})` whose dict names `folder_id` or
  `Recording.folder_id`.

Writes of other models' fields with these names are listed in ALLOWED with
the reason they stay.

The admin setting enable_folders is read in the same module too
(folders_enabled): a second reader could let a path place a recording while
folders are off, as the v1 routes, uploads, the live-session finalize and
the merge did. A get_setting('enable_folders') call outside it fails.
"""
import ast
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
OWNER = os.path.join("src", "services", "folder_assign.py")
FIELDS = {"folder_id", "folder"}

# (relative path, line text stripped) of writes that are not a recording's folder.
ALLOWED = set()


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


def _writes(tree):
    for node in ast.walk(tree):
        for target in _targets(node):
            for t in _flatten(target):
                if isinstance(t, ast.Attribute) and t.attr in FIELDS:
                    yield node.lineno, f".{t.attr} assignment"
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
        if name == "Recording" and any(k.arg in FIELDS for k in node.keywords):
            yield node.lineno, "Recording(folder_id=...)"
        if name == "setattr" and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) \
                and node.args[1].value in FIELDS:
            yield node.lineno, "setattr folder"
        if name == "update" and node.args and isinstance(node.args[0], ast.Dict):
            for key in node.args[0].keys:
                if isinstance(key, ast.Constant) and key.value == "folder_id":
                    yield node.lineno, "bulk update of folder_id"
                if isinstance(key, ast.Attribute) and key.attr == "folder_id":
                    yield node.lineno, "bulk update of folder_id"


def test_only_the_folder_assign_service_writes_a_recordings_folder():
    found = []
    for dirpath, _dirs, files in os.walk(SRC):
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, ROOT)
            if rel == OWNER:
                continue
            with open(path, encoding="utf-8") as fh:
                source = fh.read()
            lines = source.splitlines()
            for lineno, kind in _writes(ast.parse(source, filename=rel)):
                if (rel, lines[lineno - 1].strip()) in ALLOWED:
                    continue
                found.append(f"{rel}:{lineno}: {kind}: {lines[lineno - 1].strip()}")
    assert not found, ("Put a recording in a folder with src.services.folder_assign.assign_folder:\n"
                       + "\n".join(found))


def test_the_owner_writes_the_folder():
    with open(os.path.join(ROOT, OWNER), encoding="utf-8") as fh:
        writes = list(_writes(ast.parse(fh.read())))
    assert writes, "the check above would pass for the wrong reason"


def test_the_check_finds_each_kind_of_write():
    sample = (
        "r.folder_id = 1\n"
        "r.folder = f\n"
        "a.folder_id, b = 1, 2\n"
        "Recording(title='x', folder_id=3)\n"
        "setattr(r, 'folder_id', 4)\n"
        "Recording.query.filter_by(id=1).update({'folder_id': 5})\n"
        "Recording.query.filter_by(id=1).update({Recording.folder_id: 5})\n"
        "share.source_folder_id = 6\n"
        "x = r.folder_id\n"
    )
    assert [lineno for lineno, _ in _writes(ast.parse(sample))] == [1, 2, 3, 4, 5, 6, 7]


def _setting_reads(tree):
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
        if name == "get_setting" and node.args and isinstance(node.args[0], ast.Constant) \
                and node.args[0].value == "enable_folders":
            yield node.lineno


def test_only_the_folder_assign_service_reads_enable_folders():
    found = []
    for dirpath, _dirs, files in os.walk(SRC):
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, ROOT)
            if rel == OWNER:
                continue
            with open(path, encoding="utf-8") as fh:
                source = fh.read()
            lines = source.splitlines()
            found += [f"{rel}:{n}: {lines[n - 1].strip()}" for n in _setting_reads(ast.parse(source, filename=rel))]
    assert not found, ("Ask src.services.folder_assign.folders_enabled whether folders are on:\n"
                       + "\n".join(found))


def test_the_owner_reads_enable_folders():
    with open(os.path.join(ROOT, OWNER), encoding="utf-8") as fh:
        assert list(_setting_reads(ast.parse(fh.read()))), "the check above would pass for the wrong reason"
