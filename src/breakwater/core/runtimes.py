"""Execution runtimes, looked up by name when a worker runs a trial.

A task dict may name a `runtime`. The built-in runner handles tasks that don't
(Python `solve(inp)` tasks in the split-container harness). Everything else
brings its own runtime object with a `run_trial(trial, task)` method.

Runtimes register themselves when the module that defines them is imported.
The worker never imports an adapter up front: the first trial that names a
runtime triggers the import of the plugin that provides it, either a
third-party package advertising the `breakwater.benchmarks` entry point or the
in-tree module `breakwater.adapters.<name>`.
"""
import importlib
from importlib import metadata

from .suite import NOOP_SOLUTION

ENTRY_POINT_GROUP = "breakwater.benchmarks"
IN_TREE = "breakwater.adapters"

_RUNTIMES = {}


def register_runtime(name: str, runtime) -> None:
    _RUNTIMES[name] = runtime


def entry_points() -> dict:
    """Third-party benchmark plugins installed in this environment, by name."""
    return {ep.name: ep for ep in metadata.entry_points(group=ENTRY_POINT_GROUP)}


def load_plugin(name: str):
    """Import whatever provides benchmark `name` and return the loaded object."""
    ep = entry_points().get(name)
    if ep is not None:
        return ep.load()
    return importlib.import_module(f"{IN_TREE}.{name}")


def runtime_for(task: dict):
    name = task.get("runtime")
    if not name:
        return None
    if name not in _RUNTIMES:
        load_plugin(name)
    return _RUNTIMES[name]


def solution_from(task: dict, kind: str) -> str:
    """Solution source for a task dict. Reads only the dict, so it works on a
    task that arrived inside a trial spec."""
    if kind == "noop":
        if task.get("noop") is not None:
            return task["noop"]
        return NOOP_SOLUTION
    return task[kind]
