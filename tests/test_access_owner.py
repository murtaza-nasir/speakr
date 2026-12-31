"""Who may do what with a recording has one owner: src/services/recording_access.py.

The web routes, API v1, the share routes, the exports, chat, Inquire and
Ambrose, the speaker, tag, folder and event routes and the queued jobs each
decided inline whether the current user owns a recording, looked up the
user's share, applied the group-admin edit rule or let site admins through,
and the copies disagreed (an admin could change the deletion exemption of
any recording, a viewer was told a visible recording did not exist, the
legacy Inquire refused the transcript of a shared recording its own search
had found). This test reads every module under src/ and fails when another
module decides recording access itself. That a route asks for the right effect
is tested by running it (tests/test_route_rules.py). Migrations are not scanned.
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
    "get_accessible_recording_ids", "scope_condition",
    "listed_condition", "get_user_max_permissions", "validate_reshare_permissions",
    "may_delete_recordings", "grantable_permissions", "reshare_refusal",
    "authorized", "allowed_ids", "scope_refusal",
}
# The forms of the one question
RULES = {"decide", "can"}
# Calls that decide access; a function that calls one may not also let
# admins through on its own.
ACCESS_CALLS = {"can", "may", "decide", "find", "resolve", "authorized", "authorized_response",
                "is_owner", "allowed_ids", "reprocess_error"}

# Modules that write the share table and look up a user's share to do so,
# not to decide access.
SHARE_WRITERS = {
    # removes the shares of a user being deleted
    os.path.join("src", "api", "admin.py"),
}


def _modules():
    from tests._src_ast import src_modules
    return src_modules(SKIP_DIRS)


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


def _recording_names(function, rel):
    """The names that hold a recording in a function: the usual ones, and those
    assigned from an expression with the Recording model."""
    names = RECORDING_NAMES | ({"self"} if rel == RECORDING_MODEL else set())
    for n in ast.walk(function):
        bound = [(t, n.value) for t in n.targets] if isinstance(n, ast.Assign) else \
            [(n.target, n.iter)] if isinstance(n, (ast.For, ast.comprehension)) else []
        names |= {t.id for t, value in bound if isinstance(t, ast.Name) and _mentions_model(value)}
    return names


def _mentions_model(node):
    return any(isinstance(n, ast.Name) and n.id == "Recording" for n in ast.walk(node))


def _owner_comparisons(rel, tree):
    """[(function, line, code)] of every comparison of the owner of a recording:
    recording.user_id == x, Recording.user_id == x, Recording.query.filter_by(user_id=x)."""
    found = []

    def visit(node, function, names):
        for n in ast.iter_child_nodes(node):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(n, n.name, _recording_names(n, rel))
                continue
            if isinstance(n, ast.Compare) and len(n.ops) == 1 and isinstance(n.ops[0], (ast.Eq, ast.NotEq)):
                if any(isinstance(a, ast.Attribute) and a.attr == "user_id" and isinstance(a.value, ast.Name)
                       and a.value.id in names | {"Recording"} for a in (n.left, n.comparators[0])):
                    found.append((function, n.lineno, ast.unparse(n)))
            elif isinstance(n, ast.Call) and _name(n.func) == "filter_by" and _mentions_model(n.func) \
                    and any(k.arg == "user_id" for k in n.keywords):
                found.append((function, n.lineno, ast.unparse(n)))
            visit(n, function, names)

    visit(tree, None, _recording_names(tree, rel))
    return found


# Comparisons with the owner that decide no access, by module and function
NOT_ACCESS = {
    ("src/models/recording.py", "get_duplicate_info"): "copies among the recordings of the same owner",
    ("src/services/recording_ingestion.py", "lookup_duplicate"): "an upload is compared with the uploader's own files",
    ("src/services/recording_ingestion.py", "find_replayable_duplicate"): "as lookup_duplicate",
    ("src/file_exporter.py", "render_export_filename"): "two recordings of one owner may not share a file name",
    ("src/file_exporter.py", "apply_filename_template_for_user"): "renames the export files of one owner",
    ("src/services/storage_quota.py", "storage_used"): "the storage of one owner",
    ("src/services/speaker_snippets.py", "_generate_dynamic_snippets"): "a voice profile and the recordings of its owner",
    ("src/services/speaker_merge.py", "rename_speaker_in_recordings"): "as _generate_dynamic_snippets",
    ("src/services/tag_sharing.py", "_without_share"): "the owner gets no share",
    ("src/services/auto_shares.py", "apply_folder_shares"): "the owner gets no share",
    ("src/services/retention.py", "_applied_by_owner"): "who made a tag",
    ("src/services/recording_merge.py", "run_merge_job"): "an upload part goes into a recording of its uploader",
    ("src/services/job_queue.py", "_run_stitch"): "a session goes into a recording of its user (#505)",
    ("src/services/job_queue.py", "_run_ingest_upload"): "as _run_stitch",
    ("src/api/recording_sessions.py", "run_sliced_upload_ingest"): "as _run_stitch",
    ("src/services/live_transcript.py", "attach"): "a live text goes into a recording of its user",
    ("src/services/meeting_bots/service.py", "run_fetch"): "a bot goes into a recording of its user",
    ("src/services/webhook_dispatch.py", "refuse_without_access"): "the id was given to a later recording",
    ("src/api/attachments.py", "upload_attachment"): "the recording changed hands during the upload",
    ("src/api/api_v1.py", "list_recordings"): "the owner_id filter, within the listed recordings",
    ("src/api/admin.py", "admin_get_stats"): "the recordings of each account, counted",
    ("src/services/ambrose_chat_access.py", "sweep"): "the owner of a chat, joined with the recordings it used",
}


def test_no_other_module_compares_a_recordings_owner_with_a_user():
    """recording.user_id == current_user.id and its forms are
    recording_access.is_owner; Recording.user_id == current_user.id in a
    query is owned_condition (not_owned_condition)."""
    found = {}
    for rel, tree in _others():
        for function, line, code in _owner_comparisons(rel, tree):
            found.setdefault((rel.replace(os.sep, "/"), function), []).append(f"{rel}:{line}: {code}")
    offenders = [line for where, lines in found.items() if where not in NOT_ACCESS for line in lines]
    assert not offenders, "Ask src/services/recording_access.py (is_owner, owned_condition):\n" + "\n".join(offenders)
    assert set(NOT_ACCESS) <= set(found), f"no longer needed in NOT_ACCESS: {sorted(set(NOT_ACCESS) - set(found))}"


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
    (init_*_helpers(...), audit.init_access_check)
    and passed down as a parameter (tag_apply_error(..., has_access)), so a
    caller could pass another. Every module imports the owner's."""
    offenders = []
    for rel, tree in _modules():
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in RULES for t in n.targets):
                offenders.append(f"{rel}:{n.lineno} assigns {ast.unparse(n.targets[0])}")
            if isinstance(n, ast.keyword) and n.arg in RULES:
                offenders.append(f"{rel}:{n.value.lineno} passes {n.arg}=")
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for arg in n.args.args + n.args.kwonlyargs:
                    if arg.arg in RULES | {"has_access"}:
                        offenders.append(f"{rel}:{n.lineno} {n.name} takes {arg.arg}")
    assert not offenders, "Import the rule from src/services/recording_access.py:\n" + "\n".join(offenders)


def test_no_function_lets_admins_past_a_recording_check():
    """A site admin has no rights over another user's recording, except the
    API v1 delete the table grants (DELETE). A function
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
        "def f():\n existing = db.session.get(Recording, i)\n return existing.user_id != current_user.id": 1,
        "def f():\n for row in Recording.query.all():\n  x = row.user_id == uid": 1,
        "q = Recording.query.filter_by(user_id=uid).filter(Recording.id == 1)": 1,
        "q = Tag.query.filter_by(user_id=uid)": 0,
        "x = tag.user_id == current_user.id": 0,
        "x = membership.user_id == recording.user_id": 1,
        "x = recording.user_id is None": 0,
    }
    for code, expected in samples.items():
        assert len(_owner_comparisons("src/x.py", ast.parse(code))) == expected, code
    assert len(_owner_comparisons(RECORDING_MODEL, ast.parse("x = self.user_id == user.id"))) == 1


def test_the_owner_is_called_by_every_kind_of_entry_point():
    """The web routes, API v1, the share, folder, tag, speaker and event
    routes, Inquire, Ambrose, the audit log, the reprocess, trim, merge and
    upload services and the webhook and change-feed workers ask the owner."""
    owner_names = {"can", "decide", "find", "resolve", "authorized", "authorized_response", "allowed_ids", "is_owner",
                   "share_of", "shares_of",
                   "get_accessible_recording_ids", "scope_condition", "recipient_ids",
                   "still_shared_ids", "received_shares_query", "reshare_refusal", "owned_condition",
                   "shared_recording_listed"}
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
