"""Receipts: replayable evidence files, one per finding.

A receipt carries what is needed to re-check a finding on any machine with
Docker: the property that was violated, minimized witnesses, and a list of
trials to re-run with the outcome each should have. `replay()` runs them
through the real runtime (no queue needed) and reports whether the violation
still reproduces."""
import hashlib
import json
import os
import platform
import time

from ..core.config import CFG
from ..core.runner import run_trial


def _fingerprint() -> dict:
    return {"image": CFG.docker_image, "platform": platform.platform(),
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}


def receipt_id(finding: dict) -> str:
    return hashlib.sha256(json.dumps(
        {k: finding[k] for k in ("task_id", "class", "witnesses")},
        sort_keys=True, default=str).encode()).hexdigest()[:12]


def write_receipt(finding: dict, out_dir: str = "receipts", benchmark: str | None = None) -> str:
    os.makedirs(out_dir, exist_ok=True)
    body = {"receipt_version": 1, **finding, "fingerprint": _fingerprint()}
    if benchmark:
        body["benchmark"] = benchmark
    body["receipt_id"] = receipt_id(finding)
    body["repro"] = f"breakwater replay {body['receipt_id']}"
    path = os.path.join(out_dir, f"{finding['task_id']}--{finding['class']}.json")
    with open(path, "w") as f:
        json.dump(body, f, indent=2, default=str)
    return path


def _run(spec: dict, task_id: str, n: int) -> list[str]:
    outcomes = []
    for i in range(n):
        r = run_trial({"trial_id": f"replay/{task_id}/{i}", "experiment_id": "replay",
                       "task_id": task_id, "attempts": 0, "spec": spec})
        outcomes.append((r["outcome"], r["detail"]))
    return outcomes


def _check(expect: dict, runs: list) -> bool:
    outcomes = [o for o, _ in runs]
    if "outcome" in expect:
        return all(o == expect["outcome"] for o in outcomes)
    if "mixed_outcomes" in expect:
        return len(set(outcomes)) > 1
    if "mixed_case_verdicts" in expect:
        vectors = {tuple(c.get("ok") for c in d.get("cases", [])) for _, d in runs}
        return len(vectors) > 1
    if "case_ok" in expect:
        i = expect["case_ok"]
        return all(len(d.get("cases", [])) > i and
                   d["cases"][i].get("ok") == expect["equals"] for _, d in runs)
    return False


def replay(path: str, verbose=print) -> bool:
    receipt = json.load(open(path))
    verbose(f"receipt {receipt['receipt_id']}: {receipt['task_id']} "
            f"[{receipt['class']}] - {receipt['title']}")
    verbose(f"  property violated: {receipt['property']}: {receipt['property_text']}")
    quarantined = receipt.get("status") == "quarantined"
    if quarantined:
        # Triaged as a harness/adapter false positive (see studies/terminal-bench-classic/quarantine/
        # README.md). Replaying still works, but what reproduces is the harness's
        # behaviour, not a defect in the benchmark.
        triage = receipt.get("triage") or {}
        verbose(f"  quarantined [{triage.get('classification', '?')}]: "
                f"{receipt.get('quarantine_reason', '')}")
    if not receipt.get("replay"):
        verbose("  (no replay spec recorded - evidence-only receipt)")
        return True
    all_ok = True
    for item in receipt["replay"]:
        runs = _run(item["spec"], item["task_id"], item.get("n", 1))
        ok = _check(item["expect"], runs)
        all_ok = all_ok and ok
        verbose(f"  {'reproduced' if ok else 'did not reproduce'}: {item['label']} "
                f"-> {[o for o, _ in runs]} (expected {item['expect']})")
    if quarantined:
        verbose(f"  => {'harness behaviour reproduced' if all_ok else 'not reproduced'} "
                f"(quarantined: not evidence of a benchmark defect)")
    else:
        verbose(f"  => {'violation confirmed' if all_ok else 'not confirmed'}")
    return all_ok
