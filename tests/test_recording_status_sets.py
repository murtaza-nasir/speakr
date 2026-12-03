"""The recording status sets are defined once, in src/models/recording_status.py.

Routes, services and tasks each spelled out their own lists of status names,
and the lists drifted: QUEUED and STITCHING reached some copies and not
others. This test reads every module under src/ and fails on a literal list,
tuple or set that names two or more recording statuses, or on a ``.status in``
test against a literal, outside the owner module. A single comparison
(``recording.status == 'COMPLETED'``) is not a set and is allowed.
"""
import ast
import os

from src.models import recording_status as rs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
OWNER = os.path.join("src", "models", "recording_status.py")
NAMES = set(rs.RECORDING_STATUSES)

SETS = {name: getattr(rs, name) for name in dir(rs)
        if name.endswith("_STATUSES") and name != "RECORDING_STATUSES"}


def _status_names(node):
    return [e.value for e in node.elts
            if isinstance(e, ast.Constant) and e.value in NAMES]


def _is_status_attribute(node):
    return isinstance(node, ast.Attribute) and node.attr == "status"


def _offenders_in(rel, tree):
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)) and len(_status_names(node)) >= 2:
            yield f"{rel}:{node.lineno} lists {_status_names(node)}"
        elif isinstance(node, ast.Compare) and _is_status_attribute(node.left):
            for op, right in zip(node.ops, node.comparators):
                if isinstance(op, (ast.In, ast.NotIn)) and isinstance(right, (ast.List, ast.Tuple, ast.Set)) \
                        and _status_names(right):
                    yield f"{rel}:{node.lineno} tests .status against {_status_names(right)}"


def test_no_status_set_outside_the_owner_module():
    offenders = []
    for dirpath, _dirs, files in os.walk(SRC):
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, ROOT)
            if rel == OWNER:
                continue
            with open(path, encoding="utf-8") as fh:
                offenders.extend(_offenders_in(rel, ast.parse(fh.read(), filename=rel)))
    assert not offenders, ("Use a named set of src/models/recording_status.py:\n"
                           + "\n".join(sorted(offenders)))


def test_the_guard_finds_a_literal_set():
    tree = ast.parse("if r.status in ('QUEUED',): pass\nx = ['COMPLETED', 'FAILED']\n"
                     "ok = ('SUCCESS', 'COMPLETED')\n")
    assert len(list(_offenders_in("x.py", tree))) == 2


def test_every_set_names_known_statuses_once():
    for name, statuses in SETS.items():
        assert isinstance(statuses, tuple), name
        assert len(set(statuses)) == len(statuses), name
        assert set(statuses) <= NAMES, name


def test_the_sets_relate_as_documented():
    assert set(rs.IN_PROGRESS_STATUSES) == set(rs.PIPELINE_STATUSES) | {"STITCHING"}
    assert set(rs.PIPELINE_STATUSES) == set(rs.WAITING_STATUSES) | set(rs.RUNNING_STATUSES)
    assert set(rs.IN_PROGRESS_STATUSES) | set(rs.SETTLED_STATUSES) == NAMES
    assert not set(rs.IN_PROGRESS_STATUSES) & set(rs.SETTLED_STATUSES)
    assert set(rs.RESETTABLE_STATUSES) == set(rs.PIPELINE_STATUSES) | {"FAILED"}
    assert set(rs.TRANSCRIPTION_ENDED_STATUSES) == set(rs.TRANSCRIPT_STORED_STATUSES) | {"FAILED"}
    for subset in (rs.WAITING_STATUSES, rs.RUNNING_STATUSES, rs.TRANSCRIPTION_PENDING_STATUSES,
                   rs.JOB_HELD_STATUSES, rs.BUSY_DISPLAY_STATUSES):
        assert set(subset) <= set(rs.IN_PROGRESS_STATUSES), subset


def test_reprocessing_keeps_its_names():
    """Other branches import these from src/services/reprocessing.py."""
    from types import SimpleNamespace
    from src.services.reprocessing import PROCESSING_STATUSES, is_processing
    assert PROCESSING_STATUSES == rs.IN_PROGRESS_STATUSES
    assert is_processing(SimpleNamespace(status="STITCHING"))
    assert not is_processing(SimpleNamespace(status="COMPLETED"))
