"""Who may do what with a recording has one owner: src/services/recording_access.py.

The web routes, API v1, the share routes, the exports, chat, Inquire and
Ambrose, the speaker, tag, folder and event routes and the queued jobs each
decided inline whether the current user owns a recording, looked up the
user's share, applied the group-admin edit rule or let site admins through,
and the copies disagreed (an admin could change the deletion exemption of
any recording, a viewer was told a visible recording did not exist, the
legacy Inquire refused the transcript of a shared recording its own search
had found). This test reads every module under src/ and fails when another
module decides recording access itself. Migrations are not scanned.
"""
import ast
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
OWNER = os.path.join("src", "services", "recording_access.py")
SKIP_DIRS = {"migrations", "__pycache__"}

# Names a recording goes by. In src/models/recording.py `self` is one.
RECORDING_NAMES = {"recording", "rec", "r"}
RECORDING_MODEL = os.path.join("src", "models", "recording.py")
# Names a user id goes by
USER_ID_NAMES = {"user_id", "uid", "viewer_id", "shared_with_user_id"}

# The access functions; only the owner defines them.
ACCESS_FUNCTIONS = {
    "has_recording_access", "editable_recording_ids", "get_accessible_recording_ids", "scope_condition",
    "listed_condition", "get_user_max_permissions", "validate_reshare_permissions", "delete_refusal",
    "deletable_recording", "may_delete_recordings", "grantable_permissions", "reshare_refusal",
}
# Calls that decide access; a function that calls one may not also let
# admins through on its own.
ACCESS_CALLS = {"has_recording_access", "can", "find", "refusal", "is_owner", "deletable_recording",
                "delete_refusal", "reprocess_error"}

# Modules that write the share table and look up a user's share to do so,
# not to decide access.
SHARE_WRITERS = {
    # removes the shares of a user being deleted
    os.path.join("src", "api", "admin.py"),
}


def _modules():
    for dirpath, dirs, files in os.walk(SRC):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, ROOT)
                with open(path, encoding="utf-8") as fh:
                    yield rel, ast.parse(fh.read(), filename=rel)


def _others():
    return [(rel, tree) for rel, tree in _modules() if rel != OWNER]


def _name(func):
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _is_user(node):
    """A user or a user id: current_user.id, user.id, viewer.id, user_id, ctx.user_id..."""
    if isinstance(node, ast.Attribute) and node.attr == "id":
        return not (isinstance(node.value, ast.Name) and node.value.id in ("User", "Recording"))
    if isinstance(node, ast.Name):
        return node.id in USER_ID_NAMES
    if isinstance(node, ast.Attribute) and node.attr == "user_id" and isinstance(node.value, ast.Name):
        return node.value.id in ("ctx", "notice")
    return False


def _owner_comparisons(rel, tree):
    found = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Compare) and len(n.ops) == 1 and isinstance(n.ops[0], (ast.Eq, ast.NotEq))):
            continue
        sides = [n.left, n.comparators[0]]
        for a, b in (sides, sides[::-1]):
            if not (isinstance(a, ast.Attribute) and a.attr == "user_id" and isinstance(a.value, ast.Name)):
                continue
            name = a.value.id
            instance = name in RECORDING_NAMES or (name == "self" and rel == RECORDING_MODEL)
            column = name == "Recording" and ast.unparse(b) == "current_user.id"
            if (instance and _is_user(b)) or column:
                found.append(f"{rel}:{n.lineno}: {ast.unparse(n)}")
                break
    return found


def test_no_other_module_compares_a_recordings_owner_with_a_user():
    """recording.user_id == current_user.id and its forms are
    recording_access.is_owner; Recording.user_id == current_user.id in a
    query is owned_condition (not_owned_condition)."""
    offenders = []
    for rel, tree in _others():
        offenders += _owner_comparisons(rel, tree)
    assert not offenders, "Ask src/services/recording_access.py (is_owner, owned_condition):\n" + "\n".join(offenders)


def test_no_other_module_looks_up_a_users_share():
    """A user's InternalShare of a recording, the shares of a page and the
    recordings shared with a user are share_of, shares_of,
    received_shares_query and listed_condition."""
    offenders = []
    for rel, tree in _others():
        if rel in SHARE_WRITERS or rel == os.path.join("src", "models", "sharing.py"):
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Compare) and len(n.ops) == 1 and isinstance(n.ops[0], ast.Eq):
                sides = [n.left, n.comparators[0]]
                for a, b in (sides, sides[::-1]):
                    if (isinstance(a, ast.Attribute) and a.attr == "shared_with_user_id"
                            and isinstance(a.value, ast.Name) and a.value.id == "InternalShare"
                            and _is_user(b) and not (isinstance(b, ast.Name) and b.id == "shared_with_user_id")):
                        offenders.append(f"{rel}:{n.lineno}: {ast.unparse(n)}")
                        break
            if isinstance(n, ast.Call) and _name(n.func) == "filter_by":
                for k in n.keywords:
                    if k.arg == "shared_with_user_id" and _is_user(k.value) \
                            and not (isinstance(k.value, ast.Name) and k.value.id == "shared_with_user_id"):
                        offenders.append(f"{rel}:{n.lineno}: filter_by(shared_with_user_id={ast.unparse(k.value)})")
    assert not offenders, "Look the share up through src/services/recording_access.py:\n" + "\n".join(offenders)


def test_only_the_owner_defines_the_access_functions():
    offenders = [f"{rel}:{n.lineno} defines {n.name}" for rel, tree in _others() for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in ACCESS_FUNCTIONS]
    assert not offenders, "Define access rules in src/services/recording_access.py:\n" + "\n".join(offenders)


def test_no_module_is_handed_the_access_rule():
    """The rule was handed to blueprints and services at start-up
    (init_*_helpers(has_recording_access=...), audit.init_access_check)
    and passed down as a parameter (tag_apply_error(..., has_access)), so a
    caller could pass another. Every module imports the owner's."""
    offenders = []
    for rel, tree in _modules():
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "has_recording_access"
                                                 for t in n.targets):
                offenders.append(f"{rel}:{n.lineno} assigns has_recording_access")
            if isinstance(n, ast.keyword) and n.arg == "has_recording_access":
                offenders.append(f"{rel}:{n.value.lineno} passes has_recording_access=")
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for arg in n.args.args + n.args.kwonlyargs:
                    if arg.arg in ("has_recording_access", "has_access", "_has_recording_access"):
                        offenders.append(f"{rel}:{n.lineno} {n.name} takes {arg.arg}")
            if isinstance(n, ast.Constant) and n.value == "has_recording_access":
                offenders.append(f"{rel}:{n.lineno} names 'has_recording_access'")
    assert not offenders, "Import the rule from src/services/recording_access.py:\n" + "\n".join(offenders)


def test_no_function_lets_admins_past_a_recording_check():
    """A site admin has no rights over another user's recording, except the
    API v1 delete the owner grants (delete_refusal with via_api). A function
    that checks recording access may not read is_admin to widen it."""
    offenders = []
    for rel, tree in _others():
        for f in ast.walk(tree):
            if not isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            calls = {_name(c.func) for c in ast.walk(f) if isinstance(c, ast.Call)}
            if not calls & ACCESS_CALLS:
                continue
            if any(isinstance(n, ast.Attribute) and n.attr == "is_admin" for n in ast.walk(f)):
                offenders.append(f"{rel}:{f.lineno} {f.name}")
    assert not offenders, "Admin rights over a recording are recording_access's:\n" + "\n".join(offenders)


def test_the_rules_catch_the_old_forms():
    """The scans find the inline checks this refactor removed."""
    samples = {
        "if recording.user_id != current_user.id: pass": 1,
        "x = rec.user_id == user.id": 1,
        "x = r.user_id != viewer.id": 1,
        "x = recording.user_id == user_id": 1,
        "q = Recording.query.filter(Recording.user_id == current_user.id)": 1,
        "x = tag.user_id == current_user.id": 0,
        "x = membership.user_id == recording.user_id": 0,
        "x = recording.user_id is None": 0,
    }
    for code, expected in samples.items():
        assert len(_owner_comparisons("src/x.py", ast.parse(code))) == expected, code
    assert len(_owner_comparisons(RECORDING_MODEL, ast.parse("x = self.user_id == user.id"))) == 1


def test_the_owner_is_called_by_every_kind_of_entry_point():
    """The web routes, API v1, the share, folder, tag, speaker and event
    routes, Inquire, Ambrose, the audit log, the reprocess, trim, merge and
    upload services and the webhook and change-feed workers ask the owner."""
    owner_names = {"has_recording_access", "can", "find", "refusal", "is_owner", "share_of", "shares_of",
                   "editable_recording_ids", "get_accessible_recording_ids", "scope_condition", "recipient_ids",
                   "still_shared_ids", "received_shares_query", "reshare_refusal", "owned_condition",
                   "deletable_recording", "delete_refusal", "shared_recording_listed"}
    callers = {rel for rel, tree in _others()
               if any(isinstance(c, ast.Call) and _name(c.func) in owner_names for c in ast.walk(tree))}
    expected = {os.path.join(*p.split("/")) for p in (
        "src/api/recordings.py", "src/api/api_v1.py", "src/api/shares.py", "src/api/folders.py",
        "src/api/speakers.py", "src/api/events.py", "src/services/inquire_agent.py", "src/services/inquire_tools.py",
        "src/services/audit.py", "src/services/reprocessing.py", "src/services/recording_trim.py",
        "src/services/recording_merge.py", "src/services/upload_cancel.py", "src/services/webhook_dispatch.py",
        "src/services/recording_changes.py", "src/services/tag_apply.py", "src/services/tag_sharing.py",
        "src/services/auto_shares.py", "src/services/embeddings.py", "src/services/notice_conditions.py",
    )}
    assert expected <= callers, sorted(expected - callers)
