"""Verify drafted fixes on the GPU with the upstream grader, before any PR draft
claims they work.

A patch spec (reports/computeeval/<run>/drafts/<task>/verify_inputs.json) holds
some of: patched_test_files (the hidden test after the fix), fixed_solution (the
reference after the fix), counter_solution (a wrong solution the fixed test must
still reject). The checks, each `reps` gradings:

  fixed reference (or the shipped one) passes the patched test
  the shipped reference fails the patched test   (only if the reference is fixed:
                                                  shows the test now sees the bug)
  every counter solution fails the patched test
  fixed reference is sanitizer-clean             (when a reference was fixed)
"""
from __future__ import annotations

import json
from pathlib import Path

from . import problems as pr
from .audit import SAN_TOOLS, Audit


def checks_for(a: Audit, task: str, spec: dict, reps: int) -> list[tuple[str, dict, list, str, bool, int]]:
    """(check name, problem to grade, solution files, sanitizer, expect pass, reps)"""
    p = a.by_id[task]
    q = dict(p)
    if spec.get("patched_test_files"):
        q["test_files"] = spec["patched_test_files"]
    ref = pr.solution_files(p)
    fixed = spec.get("fixed_solution")
    out = [("candidate passes patched test", q, fixed or ref, "none", True, reps)]
    if fixed and spec.get("patched_test_files"):
        out.append(("shipped reference fails patched test", q, ref, "none", False, 2))
    for i, c in enumerate(spec.get("counter_solutions") or ([spec["counter_solution"]]
                                                            if spec.get("counter_solution") else [])):
        out.append((f"counter solution {i} fails patched test", q, c, "none", False, 2))
    if fixed:
        out.append(("candidate passes the sanitizer", q, fixed, spec.get("sanitizer", SAN_TOOLS), True, 2))
    return out


async def verify(a: Audit, drafts_dir: Path, reps: int = 5) -> dict:
    specs = {}
    for f in sorted(drafts_dir.glob("**/verify_inputs.json")):
        task = json.loads((f.parent / "verify_task.json").read_text())["task"]
        if task in a.by_id:
            specs[task] = (f.parent, json.loads(f.read_text()))
    trials, plan = [], {}
    for task, (d, spec) in specs.items():
        for name, q, files, san, expect, n in checks_for(a, task, spec, reps):
            ids = []
            for k in range(n):
                t = a.trial("verify", "prv", q, files, base=a.by_id[task], sanitizer=san, rep=k,
                            label=name)
                trials.append(t)
                ids.append(t["trial_id"])
            plan.setdefault(task, []).append({"check": name, "expect_pass": expect, "trials": ids})
    a.log(f"[verify] {len(specs)} drafted fixes, {len(trials)} gradings")
    await a.run("verify", trials, priority=35)
    results = {}
    for task, checks in plan.items():
        res = []
        for c in checks:
            got = [a.passed(a.rows.get(t)) for t in c["trials"]]
            ok = all(g is c["expect_pass"] for g in got)
            res.append({**c, "passed": sum(1 for g in got if g), "graded": sum(1 for g in got if g is not None),
                        "ok": ok,
                        "sanitizer": [(((a.rows.get(t) or {}).get("detail") or {}).get("sanitizer") or {})
                                      .get("status") for t in c["trials"]]})
        results[task] = {"verified": all(r["ok"] for r in res), "checks": res}
        (specs[task][0] / "verification.json").write_text(json.dumps(results[task], indent=1))
    return results
