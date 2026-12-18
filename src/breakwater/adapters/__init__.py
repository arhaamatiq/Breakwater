"""Benchmark registry.

    adapters.names()          every benchmark that can be loaded here
    adapters.get("harbor")    its Benchmark object

In-tree benchmarks are the modules listed in IN_TREE. A third-party package
adds one by advertising an entry point, with no change to this repository:

    [project.entry-points."breakwater.benchmarks"]
    mybench = "mybench_breakwater:BENCHMARK"

The entry point may name a Benchmark instance, a Benchmark subclass, or a
module with a BENCHMARK attribute.
"""
from __future__ import annotations

import importlib
import inspect

from ..core import runtimes
from .base import Benchmark

IN_TREE = ("builtin", "humaneval", "tbench", "harbor", "computeeval", "programbench", "gaia2")

_cache: dict[str, Benchmark] = {}


def names() -> list[str]:
    return sorted(set(IN_TREE) | set(runtimes.entry_points()))


def _as_benchmark(obj, name: str) -> Benchmark:
    if inspect.ismodule(obj):
        obj = getattr(obj, "BENCHMARK", None)
    if inspect.isclass(obj):
        obj = obj()
    if not isinstance(obj, Benchmark):
        raise SystemExit(f"benchmark '{name}' did not load as a breakwater.adapters.base.Benchmark")
    return obj


def get(name: str) -> Benchmark:
    if name not in _cache:
        ep = runtimes.entry_points().get(name)
        if ep is not None:
            obj = ep.load()
        elif name in IN_TREE:
            obj = importlib.import_module(f"{__name__}.{name}")
        else:
            raise SystemExit(f"unknown benchmark '{name}'; available: {', '.join(names())}")
        _cache[name] = _as_benchmark(obj, name)
    return _cache[name]
