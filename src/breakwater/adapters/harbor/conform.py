"""Conformance against the official harness.

For each recorded Harbor trial, verify the exact artifact bytes with this
runtime and compare the reward, and the per-check verdicts, with what Harbor
recorded.
"""
import json
import os
import sys

from . import runtime, task, trials


def add_arguments(p) -> None:
    p.add_argument("trials", nargs="+", help="Harbor trial directories (harbor run / download)")
    p.add_argument("--task-dir", required=True, help="the task version Harbor verified with")
    p.add_argument("-n", type=int, default=1)
    p.add_argument("--json")


def main(args, log=print) -> None:
    spec = task.parse_task(args.task_dir)
    rows, mismatches = [], 0
    for tdir in args.trials:
        name = os.path.basename(tdir.rstrip("/"))
        with open(os.path.join(tdir, "result.json")) as f:
            res = json.load(f)
        h_rewards = (res.get("verifier_result") or {}).get("rewards")
        h_pr = runtime.primary_reward(h_rewards or {})
        if h_pr is None:
            exc = (res.get("exception_info") or {}).get("exception_type")
            rows.append({"trial": name, "harbor_reward": None, "harbor_exception": exc,
                         "agree": None})
            log(f"{name[:40]:40} harbor recorded no reward ({exc}); not comparable")
            continue
        h_checks = {}
        ctrf = os.path.join(tdir, "verifier", "ctrf.json")
        if os.path.exists(ctrf):
            with open(ctrf) as f:
                for t in json.load(f).get("results", {}).get("tests", []):
                    h_checks[t.get("name", "").split("::")[-1]] = t.get("status") == "passed"
        bundle = trials.from_harbor_trial(tdir, task.artifact_paths(spec))
        for _ in range(args.n):
            v = runtime.RUNTIME.verify(spec, bundle, {}, {}, None, {})
            b_checks = {c["name"].split("::")[-1]: c["status"] == "passed" for c in v["checks"]}
            diff = sorted(n for n in set(h_checks) | set(b_checks)
                          if h_checks.get(n) != b_checks.get(n))
            same = (v["primary_reward"] == h_pr) and not diff
            mismatches += not same
            row = {"trial": name, "bundle": bundle.digest, "harbor_reward": h_pr,
                   "breakwater_reward": v["primary_reward"], "breakwater_outcome": v["outcome"],
                   "checks_compared": len(set(h_checks) | set(b_checks)),
                   "check_mismatches": diff, "agree": same}
            rows.append(row)
            log(f"{name[:40]:40} harbor={h_pr} breakwater={v['primary_reward']} "
                f"checks={row['checks_compared']} {'agree' if same else 'mismatch ' + str(diff[:5])}")
    if args.json:
        with open(args.json, "w") as f:
            json.dump({"task": spec.name, "verifier_digest": spec.digests["verifier"],
                       "rows": rows}, f, indent=2)
    scored = [r for r in rows if r["agree"] is not None]
    log(f"{len(scored) - mismatches}/{len(scored)} verifications agree with Harbor"
        f" ({len(rows) - len(scored)} Harbor trials unscored)")
    sys.exit(1 if mismatches else 0)
