"""Reproduce findings with upstream's own CLI, not with Breakwater's grader.

Writes one solutions datapack with every finding's representative broken
solution (compute-eval's own SolutionDatapack.create), runs

    compute_eval evaluate_functional_correctness --release=2026-2 --mode=local \\
        --skip_missing=True --solutions_datapack=<that datapack>

on the GPU host from the pinned (= latest main) checkout, problems from the
Hugging Face release, and reads back which broken solutions upstream passed.
Run after the audit; needs the audit's ledger (representatives).
"""
from __future__ import annotations

import json
import shlex
import subprocess
from pathlib import Path

from . import problems as pr

MAKE = r'''
import json, sys
from compute_eval.data.data_model import FileSolution, ReleaseVersion
from compute_eval.data.data_pack import SolutionDatapack
items = json.load(open(sys.argv[1]))
groups = sorted({it["group"] for it in items})
SolutionDatapack.create(sys.argv[2], [FileSolution(task_id=it["task_id"], files=it["files"]) for it in items],
                        ReleaseVersion.V2026_2, groups=groups)
print(len(items), "solutions,", len(groups), "groups")
'''


def write_inputs(reps, out_dir: Path) -> Path:
    items = [{"task_id": p["task_id"], "group": p["group"], "mutant": mu.mutant_id, "files": files}
             for p, mu, files, _ in reps]
    out_dir.mkdir(parents=True, exist_ok=True)
    f = out_dir / "representatives.json"
    f.write_text(json.dumps(items))
    (out_dir / "make_datapack.py").write_text(MAKE)
    return f


def run_on_host(host, out_dir: Path, n_workers: int = 12) -> dict:
    """host: __main__.Host. Copies the inputs, runs the upstream CLI, fetches the graded file."""
    rd = "/opt/bw-upstream-repro"
    host.ssh(f"rm -rf {rd} && mkdir -p {rd}")
    host.rsync(f"{out_dir}/", f"{rd}/")
    cmd = (f". /etc/bw-ce-env.sh && cd {rd} && /opt/grader-venv/bin/python make_datapack.py representatives.json "
           f"2026-2-bw-mutants-solutions.tar.gz && /opt/grader-venv/bin/compute_eval "
           f"evaluate_functional_correctness --release=2026-2 --skip_missing=True --mode=local "
           f"--solutions_datapack=2026-2-bw-mutants-solutions.tar.gz --n_workers={n_workers} > cli.log 2>&1; "
           f"tail -40 cli.log")
    r = host.ssh(cmd, capture=True, check=False, timeout=7200)
    (out_dir / "cli_tail.txt").write_text(r.stdout + r.stderr)
    subprocess.run(["rsync", "-az", "-e", " ".join(["ssh", *host.opts]),
                    f"{host.target}:{rd}/", f"{out_dir}/host/"], check=True)
    graded = out_dir / "host" / "2026-2-bw-mutants-graded-solutions.jsonl"
    rows = [json.loads(l) for l in graded.read_text().splitlines() if l.strip()] if graded.exists() else []
    res = {"upstream_sha": pr.UPSTREAM_SHA, "release": pr.RELEASE, "mode": "local",
           "graded": len(rows), "passed": sum(1 for x in rows if x.get("passed")),
           "per_task": {x["task_id"]: {"passed": x.get("passed"), "skipped": x.get("skipped")} for x in rows}}
    (out_dir / "upstream_cli_result.json").write_text(json.dumps(res, indent=1))
    return res
