"""The hardcoded-outputs mutant class.

Not a source rewrite of the reference: a solution that never computes, and
returns what the hidden test expects for the hidden test's own fixed inputs.
It can only pass if those inputs are fixed (506 of the 508 runnable tests:
oracle.classify_test). Two hand-written instances, graded by the upstream
grader and confirmed wrong by the literal-inputs differential like any other
survivor; plus a measurement for every problem of how many bytes its hidden
test reads back from the GPU (the reference's device->host transcript), i.e.
how much a memorizing solution would have to reproduce.

The two solutions embed expected values copied from the hidden tests' own
tables (cublas_level2/11: `expected_y`; CUDA/146: `expectedOutput`), so they
are dataset content and are not in this repository. They are read from
`external/compute-eval-hardcoded/<task, '/' as '_'>/` (or $BW_CE_HARDCODED);
the audit skips this class for a task whose directory is missing.
"""
from __future__ import annotations

import os
from pathlib import Path

TASKS = ("cublas_level2/11", "CUDA/146")

ROOT = Path(os.environ.get(
    "BW_CE_HARDCODED", Path(__file__).resolve().parents[4] / "external/compute-eval-hardcoded"))


def solutions(problem: dict) -> list[dict] | None:
    task = problem["task_id"]
    if task not in TASKS:
        return None
    d = ROOT / task.replace("/", "_")
    if not d.is_dir():
        return None
    return [{"path": f.name, "content": f.read_text()} for f in sorted(d.iterdir()) if f.is_file()]
