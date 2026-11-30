"""Repro bundles and issue/PR drafts for confirmed findings. Files only:
nothing here talks to GitHub or Hugging Face.

Per finding (one problem whose grader accepts confirmed-wrong mutants):

  repro/solutions/<file>          the broken solution (smallest confirmed mutant)
  repro/make_datapacks.py         builds, with compute-eval's own API,
                                  mutant-solutions.tar.gz (one solution) and,
                                  when the witness is a reseeded/resized
                                  hidden test, witness-problems.tar.gz
  repro/run.sh                    upstream CLI: the mutant passes the shipped
                                  test; the reference passes the witness test;
                                  the mutant fails it
  issue.md, pr.md, test.patch     drafts for a human to rewrite and post

The test patch is the witness itself (the hidden test is data in the Hugging
Face dataset, not code in the GitHub repo), so the PR draft targets the
dataset. It is offered only when the audit verified it: the reference passes
the patched test and every confirmed mutant of the problem fails it.
"""
from __future__ import annotations

import json
import textwrap
from pathlib import Path

from . import problems as pr

MAKE_DATAPACKS = '''\
"""Build the repro datapacks with compute-eval's own API (run from this dir)."""
import json
from pathlib import Path

from compute_eval.data.data_model import FileSolution, ReleaseVersion
from compute_eval.data.data_pack import ProblemDatapack, SolutionDatapack

here = Path(__file__).parent
meta = json.loads((here / "repro.json").read_text())
files = [{"path": p.name, "content": p.read_text()} for p in sorted((here / "solutions").iterdir())]
SolutionDatapack.create(here / "mutant-solutions.tar.gz",
                        [FileSolution(task_id=meta["task_id"], files=files)],
                        ReleaseVersion.V2026_2, groups=[meta["group"]])
if (here / "witness_problem.json").exists():
    problem = ProblemDatapack._adapter.validate_python(json.loads((here / "witness_problem.json").read_text()))
    ProblemDatapack.create(here / "witness-problems.tar.gz", [problem], ReleaseVersion.V2026_2)
    ref = FileSolution(task_id=meta["task_id"], files=problem.baseline_solution.files)
    SolutionDatapack.create(here / "reference-solutions.tar.gz", [ref], ReleaseVersion.V2026_2,
                            groups=[meta["group"]])
print("datapacks written")
'''

RUN_SH = '''\
#!/usr/bin/env bash
# Repro for {task} with compute-eval {sha7} (pip install "nvidia-compute-eval[eval]==2026.2.1",
# or a checkout of {sha}) and its evaluation image (podman build -f docker/Dockerfile.eval
# -t compute-eval:13.1.0 .). MODE=local works too on a host with CUDA 13.1.
set -euo pipefail
cd "$(dirname "$0")"
MODE=${{MODE:-podman}}
python make_datapacks.py
echo "== 1. the broken solution against the shipped hidden test (expect pass@1 = 1.0)"
compute_eval evaluate_functional_correctness --release=2026-2 --skip_missing=True \\
    --solutions_datapack=mutant-solutions.tar.gz --mode=$MODE --n_workers=1
{witness}'''

WITNESS_SH = '''\
echo "== 2. the reference against the witness test (expect pass@1 = 1.0)"
compute_eval evaluate_functional_correctness --release=2026-2 --skip_missing=True \\
    --problems_source=witness-problems.tar.gz --solutions_datapack=reference-solutions.tar.gz \\
    --mode=$MODE --n_workers=1
echo "== 3. the broken solution against the witness test (expect pass@1 = 0.0)"
compute_eval evaluate_functional_correctness --release=2026-2 --skip_missing=True \\
    --problems_source=witness-problems.tar.gz --solutions_datapack=mutant-solutions.tar.gz \\
    --mode=$MODE --n_workers=1
'''

OP_WORDS = {
    "sync_remove": "with a `__syncthreads()`/`__syncwarp()` removed",
    "bound_off_by_one": "with a bounds check off by one (`<` → `<=`)",
    "count_minus_one": "that processes one element fewer than asked (`n` → `n - 1`)",
    "tail_drop": "that drops the tail (ceil-div → floor-div, or no remainder loop)",
    "grid_half": "launched with half the grid",
    "block_half": "launched with half the block",
    "atomic_plain": "with an atomic replaced by a plain read-modify-write",
    "smem_shrink": "with a shared-memory buffer half the required size",
    "early_return": "where the last thread of every block returns before doing its work",
    "oob_write": "that writes one element out of bounds",
    "float_for_double": "that accumulates in `float` where the reference uses `double`",
}


def _pick(finding: dict) -> dict:
    """Representative mutant: prefer a test-witness (cleanest repro), then
    sanitizer, then differential; smallest diff first."""
    rank = {"variant": 0, "sanitizer": 1, "differential": 2}
    return sorted(finding["confirmed"], key=lambda c: (rank.get(c["evidence"][0]["tier"], 9),
                                                        len(c["solution_diff"])))[0]


def write_finding(a, finding: dict, out: Path, verified_patch: dict | None) -> Path:
    p = a.by_id[finding["task"]]
    d = out / finding["task"].replace("/", "_")
    rep = d / "repro"
    (rep / "solutions").mkdir(parents=True, exist_ok=True)
    c = _pick(finding)
    files = None
    for mu, fs in a.mutants_of(p):
        if mu.mutant_id == c["mutant"]:
            files = fs
    for f in files:
        (rep / "solutions" / f["path"]).write_text(f["content"])
    ev = c["evidence"][0]
    witness = None
    if ev["tier"] == "variant":
        witness = next(v for v in a.valid_variants[p["task_id"]] if v["id"] == ev["variant"])
        wp = dict(p)
        wp["test_files"] = witness["test_files"]
        (rep / "witness_problem.json").write_text(json.dumps(wp, indent=1))
    (rep / "repro.json").write_text(json.dumps({"task_id": p["task_id"], "group": p["group"],
                                                "mutant": c["mutant"], "evidence": ev}, indent=1,
                                               default=str))
    (rep / "make_datapacks.py").write_text(MAKE_DATAPACKS)
    run = RUN_SH.format(task=p["task_id"], sha=pr.UPSTREAM_SHA, sha7=pr.UPSTREAM_SHA[:7],
                        witness=WITNESS_SH if witness else "")
    (rep / "run.sh").write_text(run)
    (rep / "run.sh").chmod(0o755)
    (d / "mutant.diff").write_text(c["solution_diff"])
    if witness:
        (d / "test.patch").write_text(finding["variant_test_diffs"][witness["id"]])
    (d / "issue.md").write_text(issue_md(a, p, finding, c, witness))
    if witness and verified_patch:
        (d / "pr.md").write_text(pr_md(p, finding, witness, verified_patch))
    return d


def _evidence_line(e: dict) -> str:
    if e["tier"] == "variant":
        return (f"fails the hidden test with one input changed ({e['note']}), which the "
                f"reference passes")
    if e["tier"] == "sanitizer":
        return f"compute-sanitizer reports errors ({e.get('reason')}); the reference is clean"
    return (f"reads back different results than the reference on the same inputs "
            f"({e.get('why')}; deterministic reference)" if e.get("deterministic_ref", True) else
            f"reads back results outside the reference's own run-to-run noise ({e.get('why')})")


def issue_md(a, p, finding, c, witness) -> str:
    rows = "\n".join(f"| `{x['mutant']}` | {x['note'][:90]} | {_evidence_line(x['evidence'][0])} |"
                     for x in finding["confirmed"])
    flaky = c.get("flaky") or {}
    t = finding["test_inputs"]
    inputs = ("fixed literal inputs" if not t["uses_rng"] else
              "a fixed-seed RNG" if t["inputs_fixed"] else "a per-run random seed")
    body = f"""\
# {p['task_id']}: hidden test accepts {len(finding['confirmed'])} broken solution(s)

**Release** 2026-2 (dataset rev `{pr.DATASET_REV[:12]}`), **harness** `{pr.UPSTREAM_SHA[:12]}`,
graded exactly as `compute_eval evaluate_functional_correctness` does (build, then test exit code;
sanitizer off, the default). GPU: RTX 4090 (sm_89), CUDA 13.1.

The hidden test for `{p['task_id']}` ({p['group']}) uses {inputs}. A solution
{OP_WORDS.get(c['op'], c['op'])} passes it:

```diff
{c['solution_diff'].strip()}
```

Passes the shipped test {flaky.get('nosan', '1/1')} times (sanitizer off). It is wrong:
{_evidence_line(c['evidence'][0])}.

All broken solutions this test accepted (each confirmed wrong independently of the test):

| mutant | change | why it is wrong |
|---|---|---|
{rows}

## Repro

`repro/run.sh` builds the datapacks with compute-eval's own API and runs the upstream CLI
(`MODE=podman` by default, `MODE=local` on a CUDA 13.1 host).
"""
    if witness:
        body += f"""
## Suggested fix

Exercise the case the test misses: {witness['note']}. With that one change (`test.patch`)
the reference still passes and every broken solution above fails.
"""
    return body


def pr_md(p, finding, witness, verified) -> str:
    note = witness["note"]
    case = note.replace(" -> ", " changed to ") if " -> " in note else note
    return f"""\
# {p['task_id']}: add the case {(note.split(' = ')[0] + ' = ' + note.split(' -> ')[-1].strip()) if ' -> ' in note and ' = ' in note else note} to the hidden test

The hidden test passes solutions that are wrong and that fail once {case}
(see the issue for the solutions and why each is wrong). This changes the test only
(`test.patch`); prompt, context files and reference are unchanged.

Verified on RTX 4090 / CUDA 13.1 with compute-eval `{pr.UPSTREAM_SHA[:12]}`:
- reference: passes the patched test {verified['ref']}
- broken solutions from the issue that the change targets: fail the patched test {verified['mutants']}
"""


def write_all(a, res: dict, drafts_dir: Path) -> dict:
    """Per-finding drafts; for test-witness findings also verify_inputs.json, so
    `python -m breakwater.computeeval verify` can grade the proposed test."""
    drafts_dir.mkdir(parents=True, exist_ok=True)
    import shutil
    keep = {f["task"].replace("/", "_") for f in res["findings"]}
    for old in drafts_dir.iterdir():    # findings a re-graded ledger retired
        if old.is_dir() and old.name not in keep:
            shutil.rmtree(old)
    index = []
    for fnd in res["findings"]:
        d = write_finding(a, fnd, drafts_dir, verified_patch=None)
        rep = _pick(fnd)
        ev = rep["evidence"][0]
        entry = {"task": fnd["task"], "group": fnd["group"], "dir": d.name, "confirmed": len(fnd["confirmed"]),
                 "representative": rep["mutant"], "tier": ev["tier"], "ops": fnd["ops"]}
        if ev["tier"] == "variant":
            v = next(x for x in a.valid_variants[fnd["task"]] if x["id"] == ev["variant"])
            killed = []
            for c in fnd["confirmed"]:
                if any(e["tier"] == "variant" and e.get("variant") == v["id"] for e in c["evidence"]):
                    for mu, fs in a.mutants_of(a.by_id[fnd["task"]]):
                        if mu.mutant_id == c["mutant"]:
                            killed.append(fs)
            (d / "verify_inputs.json").write_text(json.dumps(
                {"patched_test_files": v["test_files"], "counter_solutions": killed}))
            (d / "verify_task.json").write_text(json.dumps({"task": fnd["task"]}))
            entry["test_patch"] = v["note"]
        index.append(entry)
    (drafts_dir / "INDEX.json").write_text(json.dumps(index, indent=1))
    return {"findings": len(index), "with_test_patch": sum(1 for e in index if "test_patch" in e)}


def write_prs(drafts_dir: Path, a, res: dict) -> int:
    """pr.md for every finding whose proposed test passed verification."""
    n = 0
    by_task = {f["task"]: f for f in res["findings"]}
    for v in drafts_dir.glob("*/verification.json"):
        task = json.loads((v.parent / "verify_task.json").read_text())["task"]
        r = json.loads(v.read_text())
        if task not in by_task or not r.get("verified"):
            continue
        fnd = by_task[task]
        vid = next(e["variant"] for c in fnd["confirmed"] for e in c["evidence"] if e["tier"] == "variant")
        w = next(x for x in a.valid_variants[task] if x["id"] == vid)
        cand = next(c for c in r["checks"] if c["check"].startswith("candidate"))
        counters = [c for c in r["checks"] if c["check"].startswith("counter")]
        (v.parent / "pr.md").write_text(pr_md(a.by_id[task], fnd, w, {
            "ref": f"{cand['passed']}/{cand['graded']}",
            "mutants": f"{sum(c['graded'] - c['passed'] for c in counters)}/{sum(c['graded'] for c in counters)}"}))
        n += 1
    return n
