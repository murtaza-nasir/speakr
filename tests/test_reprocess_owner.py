"""Every job a reprocess or an edit queues is queued by src/services/reprocessing.py.

The reprocess routes (web, bulk, API v1 single and batch) once each queued
their own jobs, with their own access and status checks, and they drifted
(#412). This test reads every module under src/ and fails on a call of
enqueue() that queues one of reprocessing.REPROCESS_JOB_TYPES, or a job type
it cannot read, outside the owning module. The job type is read from the
job_type keyword or the third positional argument.

The processing pipeline queues the summary and the translation that follow a
new transcript; those calls are listed in ALLOWED with the reason they stay.
"""
import ast
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
OWNER = os.path.join("src", "services", "reprocessing.py")

# (relative path, job type): calls outside the owner that are not a reprocess.
ALLOWED = {
    # The summary after a transcription, part of the processing of an upload.
    (os.path.join("src", "tasks", "processing.py"), "summarize"),
    # The automatic translation of a new transcript (the user's setting).
    (os.path.join("src", "tasks", "processing.py"), "translate_transcription"),
}


def _job_type(call):
    for kw in call.keywords:
        if kw.arg == "job_type":
            return kw.value
    return call.args[2] if len(call.args) >= 3 else None


def _enqueue_calls():
    for dirpath, _dirs, files in os.walk(SRC):
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, ROOT)
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                        and node.func.attr == "enqueue":
                    yield rel, node


def test_only_the_reprocessing_service_queues_a_reprocess_job():
    from src.services.reprocessing import REPROCESS_JOB_TYPES
    offenders, used = [], set()
    for rel, call in _enqueue_calls():
        if rel == OWNER:
            continue
        node = _job_type(call)
        kind = node.value if isinstance(node, ast.Constant) else None
        if kind is not None and kind not in REPROCESS_JOB_TYPES:
            continue
        if (rel, kind) in ALLOWED:
            used.add((rel, kind))
            continue
        offenders.append(f"{rel}:{call.lineno} queues {kind or 'a job type it computes'}")
    assert not offenders, "Queue it through src/services/reprocessing.py:\n" + "\n".join(offenders)
    assert used == ALLOWED, f"ALLOWED lists calls that are gone: {sorted(ALLOWED - used)}"


def test_the_owner_queues_each_kind():
    """The owner has one function per kind of job a route asks for."""
    from src.services import reprocessing
    for name in ("queue_transcription_reprocess", "queue_summary_reprocess",
                 "queue_follow_up_summary", "queue_translation"):
        assert callable(getattr(reprocessing, name)), name
