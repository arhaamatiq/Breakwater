"""FINDINGS.md for a ComputeEval audit run: every number read from the run's
own files (summary totals, stats.json, verification.json files, the upstream
CLI result, cost.json), none typed in."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from . import problems as pr


def _j(p: Path, default=None):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


def render(a, res: dict, ex: dict, out: Path) -> str:
    tot = res["totals"]
    reps = a.o.reps
    drafts = out / "drafts"
    ver = {}
    for v in drafts.glob("**/verification.json"):
        t = _j(v.parent / "verify_task.json", {}).get("task")
        if t:
            ver[t] = _j(v, {})
    verified = sorted(t for t, r in ver.items() if r.get("verified"))
    cli = _j(out / "upstream_cli_repro" / "upstream_cli_result.json", {})
    cost = _j(out / "cost.json", {})
    provs = sorted(out.glob("provenance*.json"))
    prov1 = _j(provs[0], {}) if provs else {}
    surv = res["survivors"]
    cls = Counter(s["class"] for s in surv)
    conf = [s for s in surv if s["class"] == "confirmed_wrong"]
    ops = sorted({s["op"] for s in surv} | {s for s in ex.get("survivor_classes_by_op", {})})
    graded_by_op, comp_by_op = Counter(), Counter()
    for p in a.problems:
        for mu, files in a.mutants_of(p):
            r = a.rows.get(pr.trial_id("mut", p, files, "none", 0))
            if r and r.get("outcome") is not None:
                graded_by_op[mu.op] += 1
                if (r.get("detail") or {}).get("phase") not in ("build", "validation", "source_refs"):
                    comp_by_op[mu.op] += 1
    op_rows = []
    for op in sorted(graded_by_op):
        c = Counter(s["class"] for s in surv if s["op"] == op)
        op_rows.append(f"| {op} | {graded_by_op[op]} | {comp_by_op[op]} | {sum(c.values())} | "
                       f"{c['confirmed_wrong']} | {c['equivalent']} | {c['precision_only']} | {c['inconclusive']} |")
    tiers = ex.get("confirmed_by_tier", {})
    ref_bad = ex.get("references_not_all_pass", [])
    ref_san = ex.get("references_sanitizer_not_clean", [])
    hard = res.get("hardcoded", [])
    fl = [s for s in conf if s.get("flaky") and int(s["flaky"]["nosan"].split("/")[1] or 0) > 1]
    fl_unstable = [s for s in fl if s["flaky"]["nosan"].split("/")[0] not in ("0", s["flaky"]["nosan"].split("/")[1])]
    lines = [
        "# ComputeEval grader audit (run `%s`)" % a.o.run_id, "",
        "Can ComputeEval's graders be fooled? Mutated reference solutions graded by the upstream grader,",
        "every survivor checked against an independent oracle, references and survivors re-graded for",
        "stability. All numbers below are read from this run's ledger (`ledger.jsonl`, `results.public.jsonl.gz`).", "",
        "## Pins", "",
        f"- compute-eval `{pr.UPSTREAM_SHA}` (tag {pr.UPSTREAM_TAG}); latest main at the end of the run: "
        f"`{_j(out / 'latest_main_check.json', {}).get('github_main', '?')}`",
        f"- dataset `{pr.DATASET_REPO}` @ `{pr.DATASET_REV}`, release {pr.RELEASE}, sha256 `{pr.PROBLEMS_SHA256}`",
        f"- image `{pr.BASE_IMAGE}` @ `{pr.BASE_IMAGE_DIGEST}` + the `docker/Dockerfile.eval` layers",
        f"- nvcc: {prov1.get('nvcc', '?').splitlines()[0] if prov1.get('nvcc') else '?'}; cuDNN 9.20.0.48-1; CUTLASS `{prov1.get('cutlass', '?')}`",
        *[f"- GPU ({p.stem.replace('provenance-', '')}): {_j(p, {}).get('nvidia_smi', '?')}, host CUDA "
          f"{_j(p, {}).get('cuda_driver_version', '?').replace('CUDA Version: ', '')}" for p in provs], "",
        "## How upstream decides a pass (read before running anything)", "",
        "`SolutionEvaluator._evaluate_internal`: solution files must not overwrite test files; required API",
        "names (`source_references`) must appear in the solution's parse tree; then `build_command`, then",
        "`test_command`, each with `timeout_seconds` (default 60); a non-zero exit or a timeout is a fail.",
        "Compute Sanitizer is opt-in (`--sanitizer_mode`, default `none`); when on, a run whose sanitizer",
        "result is `invalid` (timeout, missing log, non-zero exit without findings) still counts as passed.", "",
        "## Results", "",
        f"- **References**: {tot.get('problems')} runnable problems, each graded {reps}x (sanitizer off): "
        f"{tot.get('ref_20_of_20')} pass {reps}/{reps}, {tot.get('ref_not_20')} fail at least once (below)"
        + (f", {tot.get('ref_incomplete')} not fully graded" if tot.get('ref_incomplete') else "") + ".",
        f"- **Mutants**: {tot.get('generated')} graded, {tot.get('compiled')} compiled, "
        f"**{tot.get('survived')} passed the upstream grader** ({tot.get('survived', 0) / max(1, tot.get('compiled', 1)):.0%} of compiled).",
        f"- **Oracle**: {cls['confirmed_wrong']} survivors confirmed wrong, {cls['equivalent']} equivalent (no observable "
        f"difference on any input tried; discarded), {cls['precision_only']} precision-only, {cls['inconclusive']} inconclusive.",
        f"- Confirmed by: " + ", ".join(f"{k} {v}" for k, v in sorted(tiers.items(), key=lambda kv: -kv[1])) + ".",
        f"- **Findings**: {tot.get('problems_with_confirmed')} problems whose hidden test accepts at least one "
        f"confirmed-wrong solution.",
        f"- **Upstream CLI repro** (`compute_eval evaluate_functional_correctness --mode=local`, latest main): "
        f"{cli.get('passed', '?')}/{cli.get('graded', '?')} findings' broken solutions passed.",
        f"- **Fixes verified on the GPU**: {len(verified)} ({', '.join(verified)}).",
        f"- **Hardcoded outputs**: {tot.get('tests_with_fixed_inputs')} of {tot.get('problems')} hidden tests use the same "
        f"inputs on every run; {tot.get('hardcoded_passed_upstream')}/{tot.get('hardcoded_graded')} hand-written "
        f"memorizing solutions pass upstream, {tot.get('hardcoded_confirmed_wrong')} confirmed wrong by the oracle.",
        "", "### By operator", "",
        "| operator | graded | compiled | survived | confirmed wrong | equivalent | precision-only | inconclusive |",
        "|---|---|---|---|---|---|---|---|", *op_rows, "",
        "### Stability", "",
        f"- Finding representatives re-graded {a.o.flaky_reps}x sanitizer off and {a.o.flaky_san_reps}x on: "
        f"{len(fl_unstable)} of {len(fl)} pass only some of the time (flaky verdict on a wrong solution).",
        f"- Reference sanitized runs: {sum(1 for r in ref_san if 'failed' in r['statuses'])} references fail "
        f"the sanitizer gate although they pass their tests; {ex.get('reference_sanitized_runs_invalid_but_passed')} "
        "sanitized reference runs were `invalid` and still counted as passed.",
        "", "### References that are not clean", "",
        "| problem | sanitizer-off passes | failures | isolated (1 slot) |", "|---|---|---|---|",
        *[f"| {r['task']} | {r['passed']}/{r['graded']} | {r['fail_phases']} timeouts={r['timeouts']} | {r['isolated']} |"
          for r in ref_bad], "",
        "| problem | sanitized runs | reason |", "|---|---|---|",
        *[f"| {r['task']} | {r['statuses']} | {next(iter(r['reasons']), '')} |" for r in ref_san], "",
        *_barrier_section(out),
        "## Cost", "",
        f"{json.dumps(cost, indent=1) if cost else 'see cost.json'}", "",
        "## Where things are", "",
        "- `summary.md`, `per_problem.csv`: the per-problem table (generated / compiled / survived / confirmed / "
        "equivalent / flaky / sanitizer-only)",
        "- `survivors.public.json`: every survivor with its oracle evidence; `ledger.jsonl`: claim to trial ids",
        "- `drafts/reference/`, `drafts/harness/`, `drafts/mutants/<problem>/`: issue and PR drafts (files only)",
        "- `superseded_results*.public.jsonl.gz`, `concurrency_log.txt`: results re-graded after audit-side faults, and why",
        "- Not in the repository (they copy or quote the NVIDIA dataset): the drafts, `findings/`, the evidence "
        "sources, the upstream-CLI solution pack, the two hardcoded solutions, and the full `results.jsonl.gz`, "
        "`superseded_results*.jsonl.gz`, `survivors.json`. The `.public` copies keep every trial id, outcome, "
        "phase, exit code, timing, sanitizer status and oracle verdict, and drop compiler output, test output, "
        "assertion text and mutant notes (`redact.py`).",
        *(["- `barriers/`: the missing-barrier LLVM pass run (raw rows, table, ledger rows)"]
          if (Path(out) / "barriers" / "TABLE.md").exists() else []),
    ]
    return "\n".join(lines) + "\n"


def _barrier_section(out) -> list[str]:
    """The missing-barrier pass table (barriers/TABLE.md, written by `barriers`), kept on re-render."""
    t = Path(out) / "barriers" / "TABLE.md"
    return [t.read_text().strip(), ""] if t.exists() else []
