"""The recording status sets are defined once, in src/models/recording_status.py.

Routes, services and tasks each spelled out their own lists of status names,
and the lists drifted: QUEUED and STITCHING reached some copies and not
others. This test reads every module under src/ and fails on a literal list,
tuple or set that names two or more recording statuses, or on a ``.status in``
test against a literal, outside the owner module. A single comparison
(``recording.status == 'COMPLETED'``) is not a set and is allowed.

The page scripts and templates read the sets from
static/js/modules/utils/recording-status.js, which must list the same
statuses as the server module, and the Jinja templates read them from the
recording_status context variable. A page script or template that spells
out a list of two or more status names, or tests ``status === 'A' ||
status === 'B'``, fails here too.
"""
import ast
import os
import re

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
    in_progress = set(rs.IN_PROGRESS_STATUSES)
    assert in_progress == set(rs.WAITING_STATUSES) | set(rs.RUNNING_STATUSES)
    assert not set(rs.WAITING_STATUSES) & set(rs.RUNNING_STATUSES)
    assert set(rs.PIPELINE_STATUSES) == in_progress - {"STITCHING"}
    assert in_progress | set(rs.SETTLED_STATUSES) == NAMES
    assert not in_progress & set(rs.SETTLED_STATUSES)
    assert set(rs.RESETTABLE_STATUSES) == in_progress | {"FAILED"}
    assert set(rs.TRANSCRIPTION_ENDED_STATUSES) == set(rs.TRANSCRIPT_STORED_STATUSES) | {"FAILED"}
    for subset in (rs.TRANSCRIPTION_PENDING_STATUSES, rs.JOB_HELD_STATUSES):
        assert set(subset) <= in_progress, subset


def test_reprocessing_keeps_its_names():
    """Other branches import these from src/services/reprocessing.py."""
    from types import SimpleNamespace
    from src.services.reprocessing import PROCESSING_STATUSES, is_processing
    assert PROCESSING_STATUSES == rs.IN_PROGRESS_STATUSES
    assert is_processing(SimpleNamespace(status="STITCHING"))
    assert not is_processing(SimpleNamespace(status="COMPLETED"))


# The pages: static/js/modules/utils/recording-status.js mirrors the sets.
JS_OWNER = os.path.join("static", "js", "modules", "utils", "recording-status.js")
_JS_SET = re.compile(r"export const (\w+_STATUSES) = Object\.freeze\(\[([^\]]*)\]\);")
_NAME = "|".join(rs.RECORDING_STATUSES)
# A list of two or more status names: ['PENDING', 'QUEUED'] in a script, a
# Vue expression or a Jinja filter.
_LITERAL_LIST = re.compile(r"""\[\s*['"](?:%s)['"]\s*,\s*(?:['"]\w+['"]\s*,\s*)*?['"](?:%s)['"]""" % (_NAME, _NAME))
# x.status === 'COMPLETED' || x.status === 'FAILED'
_STATUS_PAIR = re.compile(r"""status\s*===?\s*['"](?:%s)['"]\s*\|\|\s*[\w.?]*status\s*===?\s*['"](?:%s)['"]"""
                          % (_NAME, _NAME))


def _js_sets():
    with open(os.path.join(ROOT, JS_OWNER), encoding="utf-8") as fh:
        text = fh.read()
    return {name: tuple(re.findall(r"'(\w+)'", body)) for name, body in _JS_SET.findall(text)}


def test_the_page_module_mirrors_the_sets():
    js = _js_sets()
    assert js, "no sets found in " + JS_OWNER
    for name, statuses in js.items():
        assert name in SETS, f"{name} is not a set of src/models/recording_status.py"
        assert statuses == SETS[name], f"{name}: {statuses} in the page module, {SETS[name]} on the server"


def _page_files():
    for top in ("static/js", "templates"):
        for dirpath, dirs, files in os.walk(os.path.join(ROOT, top)):
            dirs[:] = [d for d in dirs if d not in ("vendor", "dist", "node_modules")]
            for name in files:
                if name.endswith((".js", ".html")) and not name.endswith(".test.js"):
                    path = os.path.join(dirpath, name)
                    rel = os.path.relpath(path, ROOT)
                    if rel != JS_OWNER:
                        yield rel, path


def test_no_status_set_in_a_page_script_or_template():
    offenders = []
    for rel, path in _page_files():
        with open(path, encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                if _LITERAL_LIST.search(line) or _STATUS_PAIR.search(line):
                    offenders.append(f"{rel}:{lineno}: {line.strip()[:120]}")
    assert not offenders, ("Use a set of static/js/modules/utils/recording-status.js "
                           "(recording_status.X_STATUSES in Jinja):\n" + "\n".join(offenders))


def test_the_page_guard_finds_a_literal_set():
    assert _LITERAL_LIST.search("['PENDING', 'QUEUED', 'PROCESSING'].includes(s)")
    assert _LITERAL_LIST.search("selectattr('status', 'in', ['PENDING', 'PROCESSING'])")
    assert _STATUS_PAIR.search("r.status === 'COMPLETED' || r.status === 'FAILED'")
    assert not _LITERAL_LIST.search("['completed', 'COMPLETED'].includes(s)")


# The states of a processing job: lower case, *_JOB_STATES, mirrored the same way.
_JS_JOB_SET = re.compile(r"export const (\w*JOB_STATES) = Object\.freeze\(\[([^\]]*)\]\);")


def test_the_job_states_relate_as_documented():
    assert set(rs.ACTIVE_JOB_STATES) | set(rs.ENDED_JOB_STATES) == set(rs.JOB_STATES)
    assert not set(rs.ACTIVE_JOB_STATES) & set(rs.ENDED_JOB_STATES)
    assert not set(rs.JOB_STATES) & NAMES


def test_the_page_module_mirrors_the_job_states():
    with open(os.path.join(ROOT, JS_OWNER), encoding="utf-8") as fh:
        text = fh.read()
    js = {name: tuple(re.findall(r"'(\w+)'", body)) for name, body in _JS_JOB_SET.findall(text)}
    server = {name: getattr(rs, name) for name in dir(rs) if name.endswith("JOB_STATES")}
    assert js == server
