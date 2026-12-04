"""Check a benchmark adapter against the contract in base.py.

    breakwater benchmarks --check NAME [--source PATH] [--tasks ID,ID]

or, from an adapter's own test suite:

    from breakwater.adapters.check import check
    assert check(BENCHMARK, source="tests/data/tiny.jsonl") == []

`check` returns a list of problems, empty when the adapter conforms. It loads
tasks but runs none, so it needs no Docker and no queue.
"""
from __future__ import annotations

import inspect
import json
import re

from ..core import runtimes
from .base import Benchmark

CAPABILITIES = {"local_eval", "value_outputs"}
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def check(bench, source: str | None = None, ids: list[str] | None = None,
          load: bool = True) -> list[str]:
    problems = []
    if not isinstance(bench, Benchmark):
        return [f"{bench!r} is not a breakwater.adapters.base.Benchmark"]
    if not _NAME.match(bench.name or ""):
        problems.append(f"name {bench.name!r} must be lower-case letters, digits and underscores")
    if not bench.title:
        problems.append("title is empty")
    for method in ("prepare", "audit", "finish"):
        if not inspect.iscoroutinefunction(getattr(bench, method)):
            problems.append(f"{method} must be an async method")
    for cmd, entry in bench.commands().items():
        if not (isinstance(entry, tuple) and len(entry) == 3 and callable(entry[1])
                and callable(entry[2])):
            problems.append(f"commands()[{cmd!r}] must be (help, add_arguments, handler)")
    if bench.versions is not None:
        for attr in ("marker", "tasks_subdir", "parse", "unsupported", "task_dict", "task_id",
                     "runtime_tag", "artifact_paths", "image_tags", "patch_solution",
                     "recorded_trials", "verify"):
            if not hasattr(bench.versions, attr):
                problems.append(f"versions lacks {attr} (see audit/diff/format.py)")
    if not load:
        return problems
    try:
        tasks = bench.load(source or bench.default_source, ids)
    except NotImplementedError as e:
        return problems + [str(e)]
    if not isinstance(tasks, dict):
        return problems + [f"load() returned {type(tasks).__name__}, expected a dict"]
    if not tasks:
        problems.append("load() returned no tasks")
    if not isinstance(bench.skipped(), dict):
        problems.append("skipped() must return a dict of task -> reason")
    for tid, task in tasks.items():
        problems += [f"{tid}: {p}" for p in check_task(task)]
    return problems


def check_task(task) -> list[str]:
    """Problems with one task dict."""
    if not isinstance(task, dict):
        return [f"task is a {type(task).__name__}, expected a dict"]
    problems = []
    try:
        json.dumps(task)
    except (TypeError, ValueError) as e:
        problems.append(f"not JSON-serializable, so it cannot travel in a trial ({e})")
    caps = task.get("capabilities")
    if caps is not None and not set(caps) <= CAPABILITIES:
        problems.append(f"unknown capabilities {sorted(set(caps) - CAPABILITIES)}")
    name = task.get("runtime")
    if name:
        try:
            runtime = runtimes.runtime_for(task)
        except Exception as e:
            return problems + [f"runtime {name!r} does not load: {e}"]
        if not callable(getattr(runtime, "run_trial", None)):
            problems.append(f"runtime {name!r} has no run_trial(trial, task)")
        if not isinstance(task.get("source"), dict):
            problems.append("a task with a runtime needs a `source` dict, so that it travels "
                            "inside its trials")
        return problems
    # tasks for the built-in Python harness
    cases = task.get("cases")
    if not (isinstance(cases, list) and cases and all(isinstance(c, dict) and "input" in c
                                                      for c in cases)):
        problems.append("cases must be a non-empty list of {'input': ..., 'expected': ...}")
    for field in ("verifier", "oracle"):
        if not isinstance(task.get(field), str):
            problems.append(f"{field} must be Python source (a string)")
    if isinstance(task.get("verifier"), str) and "def check(" not in task["verifier"]:
        problems.append("verifier must define check(inp, out, expected)")
    if isinstance(task.get("oracle"), str) and "def solve(" not in task["oracle"]:
        problems.append("oracle must define solve(inp)")
    return problems
