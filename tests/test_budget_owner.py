"""The budget rules have one owner: src/services/budget.py.

The monthly token and transcription budgets were checked in five places and
the month's usage was summed in nine, and the copies drifted (the account
page took the transcription percentage from whole minutes, the statistics
overview counted the month up to today, an unlimited user had the
percentage 0 in some answers and null in others). This test reads every
module under src/ and fails when another module checks a budget, sums the
month's usage against it, reads a budget column, builds a budget message or
raises a budget exception. Migrations are not scanned.
"""
import ast
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
OWNER = os.path.join("src", "services", "budget.py")
SKIP_DIRS = {"migrations", "__pycache__"}

BUDGET_COLUMNS = {"monthly_token_budget", "monthly_transcription_budget"}
# The model defines the columns; the schema upgrade adds them by name.
COLUMN_HOMES = {os.path.join("src", "models", "user.py"), os.path.join("src", "init_db.py")}
# The old per-tracker rule functions; none may come back under these names.
RETIRED = {"check_budget", "get_monthly_usage", "get_monthly_cost", "get_user_stats"}
EXCEPTIONS = {"BudgetExceeded", "TokenBudgetExceeded", "TranscriptionBudgetExceeded"}
# The columns summed into the month's usage. The trackers, the statistics
# overview and the per-operation table of the admin token statistics sum them
# for charts by day, month and operation, not against a budget.
USAGE_COLUMNS = {("TokenUsage", "total_tokens"), ("TranscriptionUsage", "audio_duration_seconds")}
CHARTS = {
    os.path.join("src", "services", "token_tracking.py"),
    os.path.join("src", "services", "transcription_tracking.py"),
    os.path.join("src", "services", "admin_stats.py"),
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


def _name(func):
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _calls(tree, names):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call) and _name(n.func) in names]


def _others():
    return [(rel, tree) for rel, tree in _modules() if rel != OWNER]


def test_no_other_module_reads_a_budget_column():
    """A limit, its unit conversion and the unlimited case are the owner's
    (budget.limit_of, usage_summary)."""
    offenders = [f"{rel}:{n.lineno} reads .{n.attr}" for rel, tree in _others() if rel not in COLUMN_HOMES
                 for n in ast.walk(tree)
                 if isinstance(n, ast.Attribute) and n.attr in BUDGET_COLUMNS and isinstance(n.ctx, ast.Load)]
    assert not offenders, "Read the budget through src/services/budget.py:\n" + "\n".join(offenders)


def test_no_other_module_checks_or_sums_a_budget_by_the_old_names():
    offenders = []
    for rel, tree in _others():
        offenders += [f"{rel}:{c.lineno} calls {_name(c.func)}" for c in _calls(tree, RETIRED)]
        offenders += [f"{rel}:{n.lineno} defines {n.name}" for n in ast.walk(tree)
                      if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in RETIRED]
    assert not offenders, "Use budget.enforce_budget or budget.usage_summary:\n" + "\n".join(offenders)


def test_only_the_owner_builds_a_budget_message():
    offenders = [f"{rel}:{n.lineno}" for rel, tree in _others() for n in ast.walk(tree)
                 if isinstance(n, ast.Constant) and isinstance(n.value, str)
                 and n.value.startswith("server.budget.")]
    assert not offenders, "The budget messages are built by budget.check_budget:\n" + "\n".join(offenders)


def test_only_the_owner_defines_and_raises_the_budget_exceptions():
    offenders = []
    for rel, tree in _others():
        offenders += [f"{rel}:{c.lineno} builds {_name(c.func)}" for c in _calls(tree, EXCEPTIONS)]
        offenders += [f"{rel}:{n.lineno} defines {n.name}" for n in ast.walk(tree)
                      if isinstance(n, ast.ClassDef) and n.name in EXCEPTIONS]
    assert not offenders, "Raise through budget.enforce_budget:\n" + "\n".join(offenders)


def test_the_month_usage_is_summed_by_the_owner_and_the_charts_only():
    offenders = []
    for rel, tree in _others():
        if rel in CHARTS:
            continue
        offenders += [f"{rel}:{n.lineno} {n.value.id}.{n.attr}" for n in ast.walk(tree)
                      if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
                      and (n.value.id, n.attr) in USAGE_COLUMNS]
    assert not offenders, "Sum the month's usage with budget.usage_by_user or site_usage:\n" + "\n".join(offenders)


def test_the_charts_take_the_current_month_from_the_owner():
    """A chart module that picks the current month asks budget.month_bounds
    (calendar month of the server's date, end exclusive)."""
    offenders = []
    for rel, tree in _others():
        if rel not in CHARTS:
            continue
        for c in _calls(tree, {"replace"}):
            if any(k.arg == "day" for k in c.keywords):
                offenders.append(f"{rel}:{c.lineno}")
    assert not offenders, "Take the month from budget.month_bounds:\n" + "\n".join(offenders)


def test_every_enforcement_point_uses_the_owner():
    """The LLM entry points, the transcription task, the incognito route and
    the incognito transcription service call enforce_budget."""
    callers = {rel for rel, tree in _others() if _calls(tree, {"enforce_budget"})}
    assert callers == {
        os.path.join("src", "services", "llm.py"),
        os.path.join("src", "tasks", "processing.py"),
        os.path.join("src", "api", "recordings.py"),
    }
    with open(os.path.join(ROOT, "src", "services", "llm.py"), encoding="utf-8") as fh:
        llm = ast.parse(fh.read())
    entry_points = {"call_llm_completion", "call_chat_completion", "call_translation_completion"}
    # The three entry points share one completion path, which enforces the budget.
    enforced = {f.name for f in ast.walk(llm) if isinstance(f, ast.FunctionDef) and _calls(f, {"enforce_budget"})}
    assert enforced == {"_run_completion"}
    routed = {f.name for f in ast.walk(llm) if isinstance(f, ast.FunctionDef) and _calls(f, {"_run_completion"})}
    assert routed == entry_points
    with open(os.path.join(ROOT, "src", "tasks", "processing.py"), encoding="utf-8") as fh:
        proc = ast.parse(fh.read())
    enforced = {f.name for f in ast.walk(proc) if isinstance(f, ast.FunctionDef) and _calls(f, {"enforce_budget"})}
    assert enforced == {"transcribe_with_connector", "transcribe_incognito"}


def test_every_usage_display_uses_the_owner():
    """The account page, the header meter, API v1 stats, the admin user list
    and dialog, the admin token and transcription statistics, the statistics
    overview, the budget notices and the check before a meeting bot is sent."""
    names = {"usage_summary", "usage_summaries", "site_usage", "budget_level"}
    callers = {rel for rel, tree in _others() if _calls(tree, names)}
    assert callers == {
        os.path.join("src", "api", "auth.py"),
        os.path.join("src", "api", "system.py"),
        os.path.join("src", "api", "api_v1.py"),
        os.path.join("src", "api", "admin.py"),
        os.path.join("src", "services", "admin_stats.py"),
        os.path.join("src", "services", "notice_conditions.py"),
        os.path.join("src", "services", "meeting_bots", "service.py"),
    }


# --- pages colour a meter by the level the server sends ----------------------

# A percentage (pct, percentage, Pct) compared with 80 or 100, either way round.
# Math.min(pct, 100) caps a bar's width and is not a comparison.
_PCT = r"[\w.?\[\]'\"]*(?:pct|percent)\w*"
PERCENT_COMPARED = __import__("re").compile(
    r"(?i)" + _PCT + r"[\s|)0]*(?:>=|<=|>|<|===|==)\s*(?:80|100)\b"
    r"|\b(?:80|100)\s*(?:>=|<=|>|<|===|==)\s*\(?" + _PCT)
PAGE_DIRS = (("templates", ".html"), (os.path.join("static", "js"), ".js"))
PAGE_SKIP_DIRS = {"vendor", "node_modules", "dist"}


def _page_files():
    for top, ext in PAGE_DIRS:
        for dirpath, dirs, files in os.walk(os.path.join(ROOT, top)):
            dirs[:] = [d for d in dirs if d not in PAGE_SKIP_DIRS]
            for name in files:
                if name.endswith(ext) and not name.endswith((".min.js", ".test.js")):
                    yield os.path.join(dirpath, name)


def test_no_template_or_script_compares_a_budget_percentage_with_80_or_100():
    """The thresholds are budget.WARNING_PERCENT and EXCEEDED_PERCENT. A page
    colours a budget or storage meter from the level sent with it
    ('warning', 'exceeded' or null): budget.usage_summary, budget.meter_level."""
    offenders = []
    for path in _page_files():
        with open(path, encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                if PERCENT_COMPARED.search(line):
                    offenders.append(f"{os.path.relpath(path, ROOT)}:{n}: {line.strip()[:120]}")
    assert not offenders, "Colour the meter by its level:\n" + "\n".join(offenders)


def test_the_percentage_rule_catches_the_old_forms():
    for line in ("(u.token_pct || 0) >= 80", "editingUser.token_usage_percentage >= 100",
                 "{% if pct >= 100 %}", "tokenBudget.percentage >= 80 ? x : y", "100 <= row.percentage",
                 "const cls = (pct) => pct >= 100 ? a : b"):
        assert PERCENT_COMPARED.search(line), line
    for line in ("Math.min(u.token_pct || 0, 100) + '%'", "kbps >= 100", "u.token_level === 'exceeded'"):
        assert not PERCENT_COMPARED.search(line), line
