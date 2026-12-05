"""Retry, retry now, cancel, delete and clear of a job have one owner:
src/services/job_actions.py.

The owner's routes in src/api/recordings.py did these themselves, and the
admin Jobs tab would have been a second copy. This test reads every module
under src/ and fails when another module changes a job for one of these
actions: queues a failed job again (retry_count back to 0), lets a waiting job
skip its retry delay, cancels a job, deletes job rows or releases the task of
a transcription service, or builds the confirmation or refusal of an action.
Migrations are not scanned.

The worker side keeps what is its own: job_queue claims, retries after a
failure and cleans up old rows; job_cancel carries out a cancel (it is called
here); provider_tasks talks to the service; recording_deletion removes the
jobs of a deleted recording; and the account deletion of the admin page
removes the jobs of the account.
"""
import ast
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
OWNER = os.path.join("src", "services", "job_actions.py")
SKIP_DIRS = {"migrations", "__pycache__"}

WORKER = {
    os.path.join("src", "services", "job_queue.py"),
    os.path.join("src", "services", "job_cancel.py"),
    os.path.join("src", "services", "transcription", "provider_tasks.py"),
}
# Modules that delete job rows of a recording or an account that goes away.
ROW_REMOVERS = {
    os.path.join("src", "services", "recording_deletion.py"),     # the jobs of a deleted recording
    os.path.join("src", "api", "admin.py"),                       # the jobs of a deleted account
}
# Texts of the actions: their confirmations and refusals.
ACTION_TEXTS = {"server.apiMessage.jobQueuedForRetry", "server.apiMessage.jobRetryNow", "server.apiMessage.jobCanceled",
                "server.apiMessage.jobCancelRequested", "server.apiMessage.jobDeleted"}
ACTION_CODES = {"job_retry_failed_only", "job_not_retrying", "job_still_active"}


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


def _calls(tree, names):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call) and _name(n.func) in names]


def _mentions_job_model(node):
    return any(isinstance(n, ast.Name) and n.id == "ProcessingJob" for n in ast.walk(node))


def test_only_the_owner_cancels_a_job():
    """job_cancel.cancel_job carries out a cancel; job_actions.cancel decides
    who may and answers."""
    offenders = [f"{rel}:{c.lineno}" for rel, tree in _others() for c in _calls(tree, {"cancel_job"})]
    assert not offenders, "Cancel through job_actions.cancel:\n" + "\n".join(offenders)


def test_only_the_owner_and_the_worker_release_a_task_of_the_service():
    offenders = [f"{rel}:{c.lineno}" for rel, tree in _others() if rel not in WORKER
                 for c in _calls(tree, {"release_remote_task"})]
    assert not offenders, "Release through job_actions.release_provider_tasks:\n" + "\n".join(offenders)


def test_no_other_module_queues_a_failed_job_again():
    """A retry is the status queued with retry_count back to 0."""
    offenders = []
    for rel, tree in _others():
        if rel in WORKER:
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Attribute) and t.attr == "retry_count"
                                                 for t in n.targets):
                offenders.append(f"{rel}:{n.lineno} sets retry_count")
            if isinstance(n, ast.Call) and any(k.arg == "retry_count" for k in n.keywords) \
                    and _name(n.func) in {"values", "update"}:
                offenders.append(f"{rel}:{n.lineno} updates retry_count")
    assert not offenders, "Retry through job_actions.retry:\n" + "\n".join(offenders)


def test_no_other_module_lets_a_waiting_job_skip_its_retry_delay():
    offenders = []
    for rel, tree in _others():
        if rel in WORKER:
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Attribute) and t.attr == "retry_after_at"
                                                 for t in n.targets):
                offenders.append(f"{rel}:{n.lineno} sets retry_after_at")
            if isinstance(n, ast.Call) and any(k.arg == "retry_after_at" for k in n.keywords):
                offenders.append(f"{rel}:{n.lineno} updates retry_after_at")
    assert not offenders, "Retry now through job_actions.retry_now:\n" + "\n".join(offenders)


def test_no_route_changes_or_deletes_a_job():
    """src/api/: no update or delete of processing_job rows and no change of
    a job's status. The account deletion of the admin page removes the jobs
    of the account with it."""
    offenders = []
    for rel, tree in _others():
        if not rel.startswith(os.path.join("src", "api")):
            continue
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if rel in ROW_REMOVERS and func.name == "admin_delete_user":
                continue
            for n in ast.walk(func):
                if isinstance(n, ast.Call) and _name(n.func) in {"delete", "update"} \
                        and isinstance(n.func, ast.Attribute) and _mentions_job_model(n.func.value):
                    offenders.append(f"{rel}:{n.lineno} {func.name} writes processing_job rows")
                if isinstance(n, ast.Call) and _name(n.func) in {"update", "delete"} and n.args \
                        and isinstance(n.args[0], ast.Name) and n.args[0].id == "ProcessingJob":
                    offenders.append(f"{rel}:{n.lineno} {func.name} writes processing_job rows")
                if isinstance(n, ast.Assign) and any(isinstance(t, ast.Attribute) and t.attr == "status"
                                                     and isinstance(t.value, ast.Name) and "job" in t.value.id
                                                     for t in n.targets):
                    offenders.append(f"{rel}:{n.lineno} {func.name} sets a job's status")
                if isinstance(n, ast.Call) and _name(n.func) == "delete" and n.args \
                        and isinstance(n.args[0], ast.Name) and "job" in n.args[0].id:
                    offenders.append(f"{rel}:{n.lineno} {func.name} deletes a job")
    assert not offenders, "Change jobs through src/services/job_actions.py:\n" + "\n".join(offenders)


def test_only_the_owner_builds_the_confirmations_and_refusals():
    offenders = []
    for rel, tree in _others():
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) \
                    and (n.value in ACTION_TEXTS or n.value in ACTION_CODES):
                offenders.append(f"{rel}:{n.lineno} {n.value}")
    assert not offenders, "The outcomes of an action are job_actions':\n" + "\n".join(offenders)


def test_the_owner_and_the_admin_routes_call_the_owner():
    def calls_in(rel, function):
        with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        found = next(f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name == function)
        return {f"{c.func.value.id}.{c.func.attr}" for c in ast.walk(found) if isinstance(c, ast.Call)
                and isinstance(c.func, ast.Attribute) and isinstance(c.func.value, ast.Name)}

    recordings = os.path.join("src", "api", "recordings.py")
    admin = os.path.join("src", "api", "admin.py")
    assert "job_actions.retry" in calls_in(recordings, "retry_failed_job")
    assert "job_actions.cancel_or_delete" in calls_in(recordings, "delete_job")
    assert "job_actions.clear" in calls_in(recordings, "clear_completed_jobs")
    assert "job_actions.clear" in calls_in(recordings, "clear_failed_jobs")
    assert "job_actions.retire_waiting_jobs" in calls_in(recordings, "reset_status")
    assert "job_actions.bulk" in calls_in(admin, "admin_jobs_bulk")
    assert {"job_actions.clear", "job_actions.retry_matching"} <= calls_in(admin, "admin_jobs_clear")
    for function, action in (("admin_job_retry", "retry"), ("admin_job_retry_now", "retry_now"),
                             ("admin_job_cancel", "cancel"), ("admin_job_delete", "cancel_or_delete")):
        with open(os.path.join(ROOT, admin), encoding="utf-8") as fh:
            source = fh.read()
        body = source[source.index(f"def {function}("):]
        body = body[:body.index("\n\n\n")]
        assert f"job_actions.{action}" in body, function


def test_the_scans_catch_the_old_forms():
    old = ast.parse(
        "def retry_failed_job(job_id):\n"
        "    job.status = 'queued'\n    job.retry_count = 0\n"
        "def delete_job(job_id):\n    db.session.delete(job)\n"
        "    ProcessingJob.query.filter_by(recording_id=1).delete()\n"
        "    _cancel_remote(job)\n    cancel_job(job_id)\n"
        "def clear_failed_jobs():\n    ProcessingJob.query.filter(ProcessingJob.status == 'failed').delete()\n")
    assert len(_calls(old, {"cancel_job"})) == 1
    assignments = [n for n in ast.walk(old) if isinstance(n, ast.Assign)]
    assert {t.attr for n in assignments for t in n.targets} == {"status", "retry_count"}
    writes = [n for n in ast.walk(old) if isinstance(n, ast.Call) and _name(n.func) == "delete"
              and isinstance(n.func, ast.Attribute) and _mentions_job_model(n.func.value)]
    assert len(writes) == 2
