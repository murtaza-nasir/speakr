"""Cached AST loader for static ownership tests under tests/test_*_owner.py.

Walking ``src/`` and calling ``ast.parse`` on every module from scratch inside
each test function costs ~65s across the ownership test suite. Caching the
parsed trees once per worker preserves exact test semantics while eliminating
redundant disk I/O and parsing.
"""

import ast
import functools
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
DEFAULT_SKIP_DIRS = frozenset({"__pycache__"})


@functools.lru_cache(maxsize=1)
def _all_src_entries():
    entries = []
    for dirpath, dirs, files in os.walk(SRC):
        dirs[:] = sorted(d for d in dirs if d not in DEFAULT_SKIP_DIRS)
        for name in sorted(files):
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, ROOT)
            with open(path, encoding="utf-8") as fh:
                source = fh.read()
            tree = ast.parse(source, filename=rel)
            entries.append((rel, source, tree))
    return tuple(entries)


def src_modules(skip_dirs=()):
    """Return ``[(rel_path, ast.Module), ...]`` for every ``src/**/*.py``."""
    skip = set(skip_dirs)
    if not skip:
        return [(rel, tree) for rel, _src, tree in _all_src_entries()]
    return [
        (rel, tree)
        for rel, _src, tree in _all_src_entries()
        if not (set(rel.split(os.sep)) & skip)
    ]


def src_modules_with_source(skip_dirs=()):
    """Return ``[(rel_path, source, ast.Module), ...]`` for every ``src/**/*.py``."""
    skip = set(skip_dirs)
    if not skip:
        return list(_all_src_entries())
    return [
        (rel, source, tree)
        for rel, source, tree in _all_src_entries()
        if not (set(rel.split(os.sep)) & skip)
    ]
