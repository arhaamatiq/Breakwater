"""Validate a task fix with the official harness, on the exact bytes Breakwater used.

For one task:
  1. `harbor run -a oracle` and `-a nop` on the fixed task directory
     (the reference must still score 1, the no-op 0);
  2. for each named bundle (tar from Breakwater's corpus or a fixture), write it
     into a copy of the oracle trial and `harbor trial regrade` it with the
     BASE task directory and with the FIXED one, recording what Harbor itself
     records for each (reward, or the exception when no reward is written).

Usage:
  uv run python scripts/harbor_pr_check.py --harbor PATH --task NAME \\
      --base-dir DIR --fix-dir DIR --out DIR LABEL=BUNDLE.tar [...]
"""
import argparse
import glob
import json
import os
import subprocess

from breakwater.adapters.harbor.task import artifact_paths, parse_task
from breakwater.adapters.harbor.trials import to_harbor_trial
from breakwater.core.bundle import Bundle
from breakwater.core.runner import _isolated_docker_config


def newest(pattern):
    c = sorted(glob.glob(pattern), key=os.path.getmtime)
    return c[-1] if c else None


def verdict(trial_dir):
    r = json.load(open(os.path.join(trial_dir, "result.json")))
    vr = r.get("verifier_result") or {}
    exc = (r.get("exception_info") or {}).get("exception_type")
    return {"rewards": vr.get("rewards"), "exception": exc, "trial": trial_dir}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--harbor", required=True)
    ap.add_argument("--task", required=True)
    ap.add_argument("--base-dir", required=True)
    ap.add_argument("--fix-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("bundles", nargs="*")
    a = ap.parse_args()
    os.environ["DOCKER_CONFIG"] = _isolated_docker_config()
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    log = open(os.path.join(out, "harbor.log"), "a")
    res = {"task": a.task, "runs": {}, "regrades": {}}
    for agent in ("oracle", "nop"):
        jobs = os.path.join(out, f"run-{agent}")
        subprocess.run([a.harbor, "run", "-p", a.fix_dir, "-a", agent, "-o", jobs, "--yes"],
                       stdout=log, stderr=subprocess.STDOUT)
        t = newest(os.path.join(jobs, "*", f"{a.task}__*"))
        res["runs"][agent] = verdict(t) if t else {"error": "no trial dir"}
        print(agent, res["runs"][agent], flush=True)
    oracle = (res["runs"].get("oracle") or {}).get("trial")
    spec = parse_task(a.fix_dir)
    for item in a.bundles:
        label, tar = item.split("=", 1)
        b = Bundle.from_tar(open(tar, "rb").read(), artifact_paths(spec))
        src = os.path.join(out, f"src-{label}")
        if not os.path.exists(src):
            to_harbor_trial(b, oracle, src)
        res["regrades"][label] = {}
        for side, tdir in (("base", a.base_dir), ("fix", a.fix_dir)):
            rdir = os.path.join(out, f"regrade-{side}")
            os.makedirs(rdir, exist_ok=True)
            before = set(glob.glob(os.path.join(rdir, "*")))
            subprocess.run([a.harbor, "trial", "regrade", src, "-p", tdir, "-o", rdir],
                           stdout=log, stderr=subprocess.STDOUT)
            new = sorted(set(glob.glob(os.path.join(rdir, "*"))) - before, key=os.path.getmtime)
            res["regrades"][label][side] = verdict(new[-1]) if new else {"error": "no trial dir"}
        print(label, {k: (v.get("rewards"), v.get("exception")) for k, v in res["regrades"][label].items()},
              flush=True)
    json.dump(res, open(os.path.join(out, "result.json"), "w"), indent=2)


if __name__ == "__main__":
    main()
