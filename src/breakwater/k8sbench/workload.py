"""Deterministic workloads: every trial carries its own task blob.

Trial ids are ``{experiment_id}/{task_id}/r{index:06d}``; `index` runs 0..N-1
over the whole experiment, so the id set is known before submission and every
trial can be accounted for (submitted vs result vs failed vs lost).

Workloads
  cpu    N identical CPU-bound trials. One work unit = ROUNDS_PER_UNIT chained
         SHA-256 rounds inside the solve phase, so trial cost scales only with
         compute (no sleeps, no I/O). The expected digest is computed here once
         per distinct unit count and checked by the strict verifier.
  suite  the built-in suite (benchmarks/suite.py), tasks drawn uniformly.
  io     N identical I/O-bound trials: each sleeps `io_ms` and returns a digest of
         (seed, io_ms), standing in for an eval trial that mostly waits on a model
         API or a container. Measures the scheduler, not the nodes' CPUs.
  mix    each trial is a suite task with probability `suite_fraction`, else a
         CPU task whose unit count is drawn from `mix_units` with weights
         `mix_weights` (default 1,2,4,8 x base units, weights .4/.3/.2/.1: a
         short-task-heavy, long-tailed mix).

All draws come from random.Random(seed): the same arguments give byte-identical
trial specs.
"""
from __future__ import annotations

import copy
import hashlib
import random
from functools import lru_cache

from ..benchmarks.suite import TASKS, STRICT_VERIFIER

ROUNDS_PER_UNIT = 250_000          # ~0.08-0.1 s of one modern core per unit (CPython hashlib)
CPU_SEED = "breakwater-k8sbench"

CPU_SOLUTION = """\
import hashlib

def solve(inp):
    seed, rounds = inp
    h = hashlib.sha256(seed.encode()).digest()
    for _ in range(rounds):
        h = hashlib.sha256(h).digest()
    return h.hex()
"""


@lru_cache(maxsize=None)
def cpu_expected(rounds: int, seed: str = CPU_SEED) -> str:
    h = hashlib.sha256(seed.encode()).digest()
    for _ in range(rounds):
        h = hashlib.sha256(h).digest()
    return h.hex()


def cpu_task(units: int) -> dict:
    if units < 1:
        raise ValueError("units must be >= 1")
    rounds = units * ROUNDS_PER_UNIT
    return {
        "cases": [{"input": [CPU_SEED, rounds], "expected": cpu_expected(rounds)}],
        "verifier": STRICT_VERIFIER,
        "agent": CPU_SOLUTION,
        "oracle": CPU_SOLUTION,
        "k8sbench": {"kind": "cpu", "units": units, "rounds": rounds,
                     "rounds_per_unit": ROUNDS_PER_UNIT},
    }


IO_SOLUTION = """\
import hashlib
import time

def solve(inp):
    seed, wait_ms = inp
    time.sleep(wait_ms / 1000)
    return hashlib.sha256(f"{seed}:{wait_ms}".encode()).hexdigest()
"""


def io_expected(wait_ms: int, seed: str = CPU_SEED) -> str:
    return hashlib.sha256(f"{seed}:{wait_ms}".encode()).hexdigest()


def io_task(wait_ms: int) -> dict:
    if wait_ms < 0:
        raise ValueError("wait_ms must be >= 0")
    return {
        "cases": [{"input": [CPU_SEED, wait_ms], "expected": io_expected(wait_ms)}],
        "verifier": STRICT_VERIFIER,
        "agent": IO_SOLUTION,
        "oracle": IO_SOLUTION,
        "k8sbench": {"kind": "io", "wait_ms": wait_ms},
    }


def suite_task_ids() -> list[str]:
    """Built-in tasks the default split/leaky harness can execute (no custom runtime)."""
    return sorted(t for t, v in TASKS.items() if not v.get("runtime"))


def suite_task(task_id: str) -> dict:
    blob = copy.deepcopy(TASKS[task_id])
    blob["k8sbench"] = {"kind": "suite", "task": task_id}
    return blob


def build_trials(experiment_id: str, *, n: int, workload: str = "cpu", units: int = 4,
                 suite_fraction: float = 0.5, mix_units: tuple[int, ...] = (1, 2, 4, 8),
                 mix_weights: tuple[float, ...] = (0.4, 0.3, 0.2, 0.1), seed: int = 0,
                 io_ms: int = 2000, env: dict | None = None) -> list[dict]:
    """Trial dicts for db.create_experiment. `env` (optional) is passed to the
    trial's sandbox; the local backend uses it to tag Docker phase containers."""
    if n < 1:
        raise ValueError("n must be >= 1")
    if workload not in ("cpu", "io", "suite", "mix"):
        raise ValueError(f"unknown workload {workload!r}")
    if len(mix_units) != len(mix_weights):
        raise ValueError("mix_units and mix_weights differ in length")
    rng = random.Random(f"k8sbench:{workload}:{seed}")
    suite_ids = suite_task_ids()
    trials = []
    for i in range(n):
        if workload == "cpu":
            task_id, blob = f"cpu-u{units}", cpu_task(units)
        elif workload == "io":
            task_id, blob = f"io-{io_ms}ms", io_task(io_ms)
        elif workload == "suite" or rng.random() < suite_fraction:
            tid = rng.choice(suite_ids)
            task_id, blob = tid, suite_task(tid)
        else:
            u = units * rng.choices(mix_units, weights=mix_weights)[0]
            task_id, blob = f"cpu-u{u}", cpu_task(u)
        spec = {"solution": "agent", "task_blob": blob,
                "k8sbench": {"index": i, "workload": workload, "seed": seed}}
        if env:
            spec["env"] = dict(env)
        trials.append({"trial_id": f"{experiment_id}/{task_id}/r{i:06d}",
                       "task_id": task_id, "replicate": i, "spec": spec})
    return trials


def describe(trials: list[dict]) -> dict:
    """Composition of a built workload (for the report)."""
    by_task: dict[str, int] = {}
    units = 0
    for t in trials:
        by_task[t["task_id"]] = by_task.get(t["task_id"], 0) + 1
        meta = t["spec"]["task_blob"].get("k8sbench", {})
        units += meta.get("units", 0)
    return {"trials": len(trials), "by_task": dict(sorted(by_task.items())),
            "cpu_work_units_total": units, "rounds_per_unit": ROUNDS_PER_UNIT}
