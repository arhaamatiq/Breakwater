"""Single-version falsification audit, for any benchmark's tasks.

`audit(run, tasks)` runs the stage pipeline in engine.py over every task,
writes one receipt per finding into the run directory, and records the
findings on the run. An adapter that only converts tasks into the internal
representation gets this audit without writing any audit code.
"""
import asyncio
import json
import os
import time

from .. import runs
from ..findings import SEVERITY_ORDER
from ..receipts import receipt_id, write_receipt
from .engine import STAGES, TaskAudit
from .plant import plant

__all__ = ["STAGES", "TaskAudit", "audit", "plant", "scorecard"]

RESULTS_FILE = "audit.json"
SERIOUS = ("CRITICAL", "HIGH", "MEDIUM")


async def audit(run: runs.Run, tasks: dict[str, dict], *, parallel: int = 3) -> dict:
    """Audit every task in `tasks`. Returns task_id -> result."""
    sem = asyncio.Semaphore(parallel)
    results = {}

    async def one(tid: str):
        async with sem:
            t0 = time.time()
            run.log(f"[audit] {tid}: started")
            res = await TaskAudit(run.pool, tid, tasks[tid], log=run.log).run()
            results[tid] = res
            sevs = [f["severity"] for f in res["findings"]]
            run.log(f"[audit] {tid}: done in {time.time() - t0:.1f}s, "
                    f"{len(res['findings'])} finding(s) {sevs} ({res['stats']['trials']} trials)")

    await asyncio.gather(*(one(t) for t in tasks))
    record(run, results)
    return results


def record(run: runs.Run, results: dict) -> None:
    """Write receipts and the full results file; put the findings on the run."""
    receipts_dir = os.path.join(run.dir, runs.RECEIPTS_DIR)
    for tid in sorted(results):
        for f in results[tid]["findings"]:
            path = None
            if f["severity"] != "INFO":
                path = os.path.relpath(write_receipt(f, receipts_dir, run.benchmark), run.dir)
            run.add_finding(id=receipt_id(f), task_id=f["task_id"], klass=f["class"],
                            severity=f["severity"], title=f["title"], claim=f["claim"],
                            receipt=path, property=f["property"])
    with open(os.path.join(run.dir, RESULTS_FILE), "w") as fh:
        json.dump({"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "tasks": results},
                  fh, indent=2, default=str)


def scorecard(results: dict, tasks: dict[str, dict]) -> tuple[list[str], dict]:
    """Per-task table, plus how the audit did on tasks with a planted flaw."""
    lines = [f"{'task':34} {'planted flaw':34} findings", "-" * 100]
    hits = misses = false_alarms = 0
    for tid in sorted(results):
        planted = tasks[tid].get("planted_flaw") or "-"
        fs = sorted(results[tid]["findings"], key=lambda f: SEVERITY_ORDER.index(f["severity"]))
        shown = ", ".join(f"{f['class']}[{f['severity'][0]}]" for f in fs) or "(clean)"
        lines.append(f"{tid:34} {planted:34} {shown}")
        serious = [f for f in fs if f["severity"] in SERIOUS]
        if planted != "-":
            hits += bool(serious)
            misses += not serious
        elif any(f["severity"] in ("CRITICAL", "HIGH") for f in fs):
            false_alarms += 1
    n_planted = sum(1 for t in results if tasks[t].get("planted_flaw"))
    lines.append("-" * 100)
    score = {"planted": n_planted, "detected": hits, "missed": misses,
             "critical_or_high_on_unplanted": false_alarms}
    if n_planted:
        lines.append(f"planted flaws detected: {hits}/{n_planted}   missed: {misses}   "
                     f"CRITICAL/HIGH on tasks with no planted flaw: {false_alarms}")
    return lines, score
