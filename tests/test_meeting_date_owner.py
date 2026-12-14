"""A meeting date a client sends is read in one place: src/utils/dates.py, parse_meeting_date.

The web save, the API v1 PATCH and the uploads each parsed meeting_date
themselves, and they drifted: a date alone was midnight UTC on the API and
the uploads (the previous day west of UTC) and the stored time of day on the
web save, and the duplicate lookup of an upload read the value apart from
the upload. This test reads every module under src/ and fails, outside the
owning module, on:

- a write of a meeting date (an assignment to `<x>.meeting_date`, or a
  `meeting_date=` keyword in a `Recording(...)` or `UploadJoinPart(...)`
  call) whose value is computed in place: anything other than None, a
  variable, an attribute, a call of parse_meeting_date, or min/max of
  stored dates;
- a date parse (fromisoformat, strptime, dateutil) in a function that
  writes a meeting date or reads the `meeting_date` field of a request
  (`x['meeting_date']`, `x.get('meeting_date')`);
- a function that reads the `meeting_date` field of a request and never
  calls parse_meeting_date.

Functions listed in ALLOWED read the field for another reason, given with
each.
"""
import ast
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
OWNER = os.path.join("src", "utils", "dates.py")
FIELD = "meeting_date"
OWNER_FUNCTION = "parse_meeting_date"
MODELS = {"Recording", "UploadJoinPart"}
PARSERS = {"fromisoformat", "strptime", "isoparse", "parse_datetime"}
STORED = {"min", "max"}

# (relative path, function name): reads of the field that are not a client's value.
ALLOWED = {
    # The column description of the DATE to DATETIME migration.
    (os.path.join("src", "init_db.py"), "_run_migrations"),
}


def _call_name(node):
    func = node.func
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None


def _plain_value(node):
    """None, a variable, an attribute, the owner's parse, or min/max of those."""
    if isinstance(node, ast.Constant) and node.value is None:
        return True
    if isinstance(node, (ast.Name, ast.Attribute)):
        return True
    if isinstance(node, ast.IfExp):
        return _plain_value(node.body) and _plain_value(node.orelse)
    if isinstance(node, ast.BoolOp):
        return all(_plain_value(v) for v in node.values)
    if isinstance(node, ast.Call):
        name = _call_name(node)
        if name == OWNER_FUNCTION:
            return True
        if name in STORED:
            return True
    return False


def _is_dateutil_parse(node):
    func = node.func
    return isinstance(func, ast.Attribute) and func.attr == "parse" \
        and isinstance(func.value, ast.Name) and func.value.id in ("parser", "dateutil_parser")


def _writes(func):
    """(line, value) of each meeting date write in the function body."""
    for node in ast.walk(func):
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Attribute) and t.attr == FIELD and node.value is not None:
                    yield node.lineno, node.value
        if isinstance(node, ast.Call) and _call_name(node) in MODELS:
            for k in node.keywords:
                if k.arg == FIELD:
                    yield node.lineno, k.value


def _reads_field(func):
    for node in ast.walk(func):
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) \
                and isinstance(node.slice, ast.Constant) and node.slice.value == FIELD:
            return node.lineno
        if isinstance(node, ast.Call) and _call_name(node) == "get" and node.args \
                and isinstance(node.args[0], ast.Constant) and node.args[0].value == FIELD:
            return node.lineno
    return None


def _functions(tree):
    """Each function, without the functions defined inside it."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node


def _own_nodes(func):
    """The function's body, leaving out nested functions (checked on their own)."""
    clone = ast.FunctionDef(name=func.name, args=func.args, decorator_list=[], returns=None,
                            type_comment=None, lineno=func.lineno, col_offset=0,
                            body=[_strip(stmt) for stmt in func.body])
    return clone


def _strip(node):
    class _Remover(ast.NodeTransformer):
        def visit_FunctionDef(self, n):
            return None

        visit_AsyncFunctionDef = visit_FunctionDef
    import copy
    return _Remover().visit(copy.deepcopy(node)) or ast.Pass()


def _offenders(tree, rel):
    out = []
    for func in _functions(tree):
        own = _own_nodes(func)
        writes = list(_writes(own))
        for lineno, value in writes:
            if not _plain_value(value):
                out.append((rel, func.name, f"{rel}:{lineno} meeting date computed in place in {func.name}"))
        read_line = _reads_field(own)
        if not writes and read_line is None:
            continue
        calls = [n for n in ast.walk(own) if isinstance(n, ast.Call)]
        for call in calls:
            if _call_name(call) in PARSERS or _is_dateutil_parse(call):
                out.append((rel, func.name, f"{rel}:{call.lineno} date parsed in {func.name}, which handles meeting_date"))
        if read_line is not None and not any(_call_name(c) == OWNER_FUNCTION for c in calls):
            out.append((rel, func.name, f"{rel}:{read_line} {func.name} reads meeting_date without {OWNER_FUNCTION}"))
    return out


@pytest.mark.slow
def test_only_the_dates_module_parses_a_meeting_date():
    offenders, used = [], set()
    for dirpath, _dirs, files in os.walk(SRC):
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, ROOT)
            if rel == OWNER:
                continue
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=rel)
            for rel_, func, message in _offenders(tree, rel):
                if (rel_, func) in ALLOWED:
                    used.add((rel_, func))
                    continue
                offenders.append(message)
    assert not offenders, ("Read a client's meeting_date with parse_meeting_date "
                           "(src/utils/dates.py):\n" + "\n".join(offenders))
    assert used == ALLOWED, f"ALLOWED lists functions that are gone: {sorted(ALLOWED - used)}"


def test_the_checker_catches_each_form():
    source = '''
def save(recording, data):
    recording.meeting_date = to_utc_naive(datetime.fromisoformat(data['meeting_date']))

def create(form):
    return Recording(meeting_date=datetime.strptime(form.get('meeting_date'), '%Y-%m-%d'))

def lookup(form):
    raw = form.get('meeting_date')
    return raw

def edit(recording, value):
    recording.meeting_date = datetime.combine(value, time(12))
'''
    found = [m for _r, _f, m in _offenders(ast.parse(source), "x.py")]
    assert any("x.py:3 meeting date computed in place in save" in m for m in found), found
    assert any("x.py:3 date parsed in save" in m for m in found), found
    assert any("x.py:6 meeting date computed in place in create" in m for m in found), found
    assert any("x.py:9 lookup reads meeting_date" in m for m in found), found
    assert any("x.py:13 meeting date computed in place in edit" in m for m in found), found


def test_the_checker_accepts_the_owner_and_stored_dates():
    source = '''
def save(recording, data):
    recording.meeting_date = parse_meeting_date(data['meeting_date'])

def merge(sources, now):
    dates = [r.meeting_date for r in sources if r.meeting_date]
    return Recording(meeting_date=min(dates) if dates else now)

def stitch(recording, session):
    if not recording.meeting_date:
        recording.meeting_date = session.created_at
'''
    assert _offenders(ast.parse(source), "x.py") == []
