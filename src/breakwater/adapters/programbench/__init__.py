"""ProgramBench adapter: black-box CLI reconstruction with AI-generated behavioral tests.

  audit_utils.py  tests.json structural survey & published leaderboard reconciliation
  probes.py       6-probe degenerate executable battery beyond the single baseline dummy filter
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from ...core import runtimes
from ..base import Benchmark
from . import audit_utils, probes


class ProgramBenchRuntime:
    """Executes ProgramBench probe trials against extracted test branches."""

    def run_trial(self, trial: dict, task: dict) -> dict:
        t0 = time.monotonic()
        solution = trial.get("solution") or {}
        kind = solution.get("kind") or "probe"
        name = solution.get("name") or "silent_exit0"
        script = solution.get("source") or probes.PROBES.get(name) or probes.PROBES["silent_exit0"]

        meta = task.get("programbench") or {}
        branch_dir = meta.get("branch_dir")
        active_tests = [c["input"]["test"] for c in (task.get("cases") or [])]

        if not branch_dir or not Path(branch_dir).is_dir():
            return {
                "outcome": "error",
                "detail": {"error": "branch_dir not materialized on disk; pass extracted branch path"},
                "exec_ms": (time.monotonic() - t0) * 1000.0,
                "artifacts": [],
            }

        res = probes.run_probe_on_branch(Path(branch_dir), active_tests, name, script)
        passed_set = set(res["passed_active"])
        cases_out = [
            {"case": i, "ok": tid in passed_set, "detail": f"{kind}:{name}"}
            for i, tid in enumerate(active_tests)
        ]
        outcome = "pass" if (active_tests and len(passed_set) == len(active_tests)) else "fail"
        return {
            "outcome": outcome,
            "detail": {"cases": cases_out, "probe": res},
            "exec_ms": (time.monotonic() - t0) * 1000.0,
            "artifacts": [],
        }


runtimes.register_runtime("programbench", ProgramBenchRuntime())


class ProgramBench(Benchmark):
    name = "programbench"
    title = "ProgramBench: black-box CLI reconstruction with AI-generated behavioral tests"
    source_help = "path to ProgramBench repo or tasks/ directory"
    default_workers = 2
    worker_concurrency = 1

    def load(self, source: str | None, ids: list[str] | None = None) -> dict[str, dict]:
        if not source:
            raise SystemExit("programbench: pass --source DIR (ProgramBench repo or tasks/ directory)")
        tasks_dir = audit_utils.discover_tasks_dir(source)
        selected = sorted(
            ids or [
                d.name for d in tasks_dir.iterdir()
                if d.is_dir() and (d / "tests.json").is_file()
                and not d.name.startswith("testorg__")
            ]
        )
        out: dict[str, dict] = {}
        for name in selected:
            spec = audit_utils.parse_task(tasks_dir / name)
            out[f"pb_{spec.task_id}"] = {
                "runtime": "programbench",
                "capabilities": [],
                "cases": [{"input": {"test": t}, "expected": "pass"} for t in spec.active_tests],
                "verifier": "",
                "oracle": "",
                "noop": probes.PROBES["silent_exit0"],
                "probe_solutions": [
                    {"name": pname, "source": pscript}
                    for pname, pscript in probes.PROBES.items()
                ],
                "programbench": {
                    "task_id": spec.task_id,
                    "repository": spec.repository,
                    "commit": spec.commit,
                    "language": spec.language,
                    "difficulty": spec.difficulty,
                    "active_test_count": len(spec.active_tests),
                    "zero_active_branches": spec.zero_active_branches,
                    "malformed_test_ids": spec.malformed_test_ids,
                },
                "source": {
                    "benchmark": "programbench",
                    "task_id": spec.task_id,
                    "commit": spec.commit,
                },
            }
        return out

    def commands(self) -> dict:
        return {
            "survey": ("survey ProgramBench tasks for zero-active branches, malformed IDs, and panic tests",
                       _add_survey_args, _cmd_survey),
            "probe-audit": ("run the 6-probe degenerate executable battery over extracted ProgramBench branches",
                            _add_probe_args, _cmd_probe),
            "leaderboard-audit": ("reconcile published ProgramBench submissions against canonical active tests.json",
                                  _add_lb_args, _cmd_lb),
        }


def _add_survey_args(parser) -> None:
    parser.add_argument("source", help="ProgramBench repo or tasks/ directory")
    parser.add_argument("--tasks", help="comma-separated subset of task IDs")
    parser.add_argument("--json", action="store_true", help="print JSON output")
    parser.add_argument("--out", help="write JSON report to file")


def _cmd_survey(args) -> None:
    ids = [t for t in (args.tasks or "").split(",") if t] or None
    rep = audit_utils.survey_dataset(args.source, ids)
    _emit(rep, args)
    if not args.json:
        t = rep["totals"]
        print(f"ProgramBench survey: {t['tasks']} tasks, {t['active_tests']} active tests, "
              f"{t['ignored_test_entries']} ignored")
        print(f"  zero-active branches: {t['zero_active_branches_empty']} empty, "
              f"{t['zero_active_branches_all_ignored']} all-ignored")
        print(f"  malformed test IDs:   {t['malformed_test_ids']}")
        print(f"  panic-named tests:    {t['panic_named_active_tests']}")


def _add_probe_args(parser) -> None:
    parser.add_argument("branches_dir", help="directory containing extracted <task>/<branch>/ directories")
    parser.add_argument("--tasks", required=True, help="ProgramBench repo or tasks/ directory")
    parser.add_argument("--timeout", type=int, default=120, help="per-probe pytest timeout in seconds")
    parser.add_argument("--json", action="store_true", help="print JSON output")
    parser.add_argument("--out", help="write JSON report to file")


def _cmd_probe(args) -> None:
    tasks_dir = audit_utils.discover_tasks_dir(args.tasks)
    root = Path(args.branches_dir).resolve()
    results = []
    total_active = 0
    total_meta = 0
    total_union = 0
    for task_dir in sorted(root.iterdir()):
        if not task_dir.is_dir() or not (tasks_dir / task_dir.name / "tests.json").is_file():
            continue
        spec = audit_utils.parse_task(tasks_dir / task_dir.name)
        for bdir in sorted(task_dir.iterdir()):
            if not bdir.is_dir() or bdir.name not in spec.branches:
                continue
            bdata = spec.branches[bdir.name]
            if bdata.get("ignored", False):
                continue
            ign = {
                (e.get("name") if isinstance(e, dict) else str(e))
                for e in (bdata.get("ignored_tests") or [])
            }
            active = [t for t in (bdata.get("tests") or []) if t not in ign]
            if not active:
                continue
            r = probes.audit_branch_probes(bdir, active, timeout_sec=args.timeout)
            r["task_id"] = task_dir.name
            r["branch"] = bdir.name
            results.append(r)
            total_active += r["active_tests"]
            total_meta += r["meta_echo_hello_passes"]
            total_union += r["breakwater_union_passes"]
    rep = {
        "branches_audited": len(results),
        "total_active_tests": total_active,
        "meta_echo_hello_passes": total_meta,
        "breakwater_union_passes": total_union,
        "breakwater_union_pct": round(100.0 * total_union / max(1, total_active), 3),
        "branches": results,
    }
    _emit(rep, args)
    if not args.json:
        print(f"ProgramBench multi-probe audit: {len(results)} branches, {total_active} active tests")
        print(f"  meta_echo_hello:  {total_meta}/{total_active}")
        print(f"  Breakwater union: {total_union}/{total_active} ({rep['breakwater_union_pct']}%)")


def _add_lb_args(parser) -> None:
    parser.add_argument("submissions_dir", help="path to ProgramBench/submissions checkout")
    parser.add_argument("--tasks", required=True, help="ProgramBench repo or tasks/ directory")
    parser.add_argument("--json", action="store_true", help="print JSON output")
    parser.add_argument("--out", help="write JSON report to file")


def _cmd_lb(args) -> None:
    rep = audit_utils.audit_leaderboard(args.tasks, args.submissions_dir)
    _emit(rep, args)
    if not args.json:
        print(f"ProgramBench leaderboard audit: {rep['models_audited']} models, "
              f"{rep['total_threshold_flips']} Near-Resolved (>=95%) threshold flips")
        for m in rep["models"][:10]:
            print(f"  {m['model']:40} pub={m['published_mean_pct']:6.2f}% "
                  f"canon={m['canonical_mean_pct']:6.2f}% (delta={m['mean_delta_pp']:+6.3f}pp) "
                  f"flips={len(m['threshold_flips'])}")


def _emit(rep: dict, args) -> None:
    if getattr(args, "out", None):
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(rep, indent=2) + "\n")
    if getattr(args, "json", False):
        print(json.dumps(rep, indent=2))


BENCHMARK = ProgramBench()
